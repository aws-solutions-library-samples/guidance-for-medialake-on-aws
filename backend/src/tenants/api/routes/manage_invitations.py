"""Tenant invitation routes — invitations and accept.

Admin surface (5.9), gated by the member dual-path (platform admin
manages any tenant; tenant admin only their own):
  * ``POST   /tenants/<id>/invitations``            — invite by email (7-day TTL)
  * ``GET    /tenants/<id>/invitations``            — list (status derived)
  * ``POST   /tenants/<id>/invitations/<email>/resend`` — refresh TTL + token
  * ``DELETE /tenants/<id>/invitations/<email>``    — revoke

Invitee surface (5.10) — self-service (the caller acts on their own invite via
its token), permission-less at the edge + validated in-handler:
  * ``POST   /invitations/accept``                  — JIT-create + membership

Direct-add of an existing user coexists (``POST /tenants/<id>/members``, 5.2).
"""

import os
import secrets

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer

from domain.events import MemberAdded
from infra.identity_directory import member_projection
from infra.repository import InvitationRepository, MemberRepository, TenantRepository
from models import AcceptInvitationRequest, CreateInvitationRequest, InvitationResponse
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.auth_utils import require_platform_or_tenant_admin
from shared_utilities.events import publish_event

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("TENANTS_TABLE_NAME", "")
USERS_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")

repository = TenantRepository(TABLE_NAME)
invitation_repository = InvitationRepository(TABLE_NAME)
member_repository = MemberRepository(USERS_TABLE_NAME) if USERS_TABLE_NAME else None


def _require_invite(tenant_id: str) -> None:
    """Dual-path invite gate: platform any tenant, tenant own."""
    require_platform_or_tenant_admin(
        get_current_context(),
        tenant_id,
        platform_scope="platform.members:write",
        tenant_scope="members:invite",
    )


# ---------------------------------------------------------------------------
# Admin surface
# ---------------------------------------------------------------------------


@app.post("/tenants/<tenant_id>/invitations")
@tracer.capture_method
def create_invitation(tenant_id: str):
    """Invite a person by email to the tenant (7-day TTL)."""
    metrics.add_metric(name="CreateInvitation", unit=MetricUnit.Count, value=1)
    _require_invite(tenant_id)

    if not repository.get_tenant(tenant_id):
        return error_response(404, "TENANT_NOT_FOUND", f"Tenant '{tenant_id}' not found")

    request = parse_request_body(app, CreateInvitationRequest)
    ctx = get_current_context()
    token = secrets.token_urlsafe(32)

    item = invitation_repository.create_invitation(
        tenant_id=tenant_id,
        email=request.email,
        role=request.role,
        token=token,
        invited_by=ctx.user_id,
    )
    logger.info("Invitation created", extra={"tenant_id": tenant_id, "email": request.email})
    return json_response(
        InvitationResponse.from_item(item).model_dump(mode="json", by_alias=True),
        status_code=201,
    )


@app.get("/tenants/<tenant_id>/invitations")
@tracer.capture_method
def list_invitations(tenant_id: str):
    """List the tenant's invitations (status derived; expired past TTL)."""
    metrics.add_metric(name="ListInvitations", unit=MetricUnit.Count, value=1)
    _require_invite(tenant_id)

    items = invitation_repository.list_invitations(tenant_id)
    return paginated_response(
        items=[
            InvitationResponse.from_item(i).model_dump(mode="json", by_alias=True) for i in items
        ],
        next_cursor=None,
        page_size=len(items),
    )


@app.post("/tenants/<tenant_id>/invitations/<email>/resend")
@tracer.capture_method
def resend_invitation(tenant_id: str, email: str):
    """Resend — issue a fresh token + reset the 7-day TTL (only if pending/expired)."""
    metrics.add_metric(name="ResendInvitation", unit=MetricUnit.Count, value=1)
    _require_invite(tenant_id)

    existing = invitation_repository.get_invitation(tenant_id, email)
    if not existing:
        return error_response(404, "INVITATION_NOT_FOUND", "No invitation for that email")
    if existing.get("status") == "accepted":
        return error_response(409, "ALREADY_ACCEPTED", "This invitation was already accepted")

    ctx = get_current_context()
    token = secrets.token_urlsafe(32)
    item = invitation_repository.create_invitation(
        tenant_id=tenant_id,
        email=email,
        role=existing.get("role", "viewer"),
        token=token,
        invited_by=ctx.user_id,
    )
    return json_response(InvitationResponse.from_item(item).model_dump(mode="json", by_alias=True))


@app.delete("/tenants/<tenant_id>/invitations/<email>")
@tracer.capture_method
def revoke_invitation(tenant_id: str, email: str):
    """Revoke a pending invitation."""
    metrics.add_metric(name="RevokeInvitation", unit=MetricUnit.Count, value=1)
    _require_invite(tenant_id)

    existing = invitation_repository.get_invitation(tenant_id, email)
    if not existing:
        return error_response(404, "INVITATION_NOT_FOUND", "No invitation for that email")

    invitation_repository.set_status(tenant_id, email, existing.get("token", ""), "revoked")
    return no_content_response()


# ---------------------------------------------------------------------------
# Invitee surface
# ---------------------------------------------------------------------------


@app.post("/invitations/accept")
@tracer.capture_method
def accept_invitation():
    """Accept an invitation via its token — JIT membership (self-service).

    Permission-less at the edge (the caller acts on their own invite); validated
    here by the token + branch handling (expired / already-accepted / revoked).
    """
    metrics.add_metric(name="AcceptInvitation", unit=MetricUnit.Count, value=1)

    if not member_repository:
        return error_response(500, "INTERNAL_ERROR", "Users table not configured")

    request = parse_request_body(app, AcceptInvitationRequest)
    invite = invitation_repository.get_by_token(request.token)
    if not invite:
        return error_response(404, "INVITATION_NOT_FOUND", "This invitation link is not valid")

    status = invite.get("status")
    if status == "expired":
        return error_response(410, "INVITATION_EXPIRED", "This invitation has expired")
    if status == "accepted":
        return error_response(409, "ALREADY_ACCEPTED", "This invitation was already accepted")
    if status == "revoked":
        return error_response(410, "INVITATION_REVOKED", "This invitation was revoked")

    ctx = get_current_context()
    tenant_id = invite["tenant_id"]
    role = invite.get("role", "viewer")
    user_id = ctx.user_id  # JIT: the authenticated caller becomes the member

    # The invitation is addressed to a specific email — only THAT person may
    # accept it. Without this a token alone would let any authenticated user join
    # a tenant they were never invited to. Compare case-insensitively; if the
    # signed-in account's email differs, tell the caller to sign in as the invited
    # address (the frontend renders a distinct "wrong account" branch for this).
    invited_email = (invite.get("email") or "").strip().lower()
    caller_email = (ctx.email or "").strip().lower()
    # Fail closed: once an invite is addressed to an email, the caller's verified
    # email MUST match it. Dropping the earlier ``and caller_email`` clause means
    # a missing/empty caller email is now rejected too (previously it silently
    # skipped the check, letting any authenticated user accept the invite).
    if invited_email and invited_email != caller_email:
        return error_response(
            403,
            "INVITATION_WRONG_ACCOUNT",
            "This invitation was sent to a different email address. "
            "Please sign in with the invited account to accept it.",
        )

    # Idempotent: a replayed accept (or an existing membership) is a no-op.
    # The users-list row is stored in the same write (best-effort, as for add).
    member_repository.store.ensure(
        user_id,
        tenant_id,
        role=role,
        invited_by=invite.get("invited_by"),
        projection=member_projection(user_id),
    )

    # Bind active tenant if the accepter had none.
    member_repository.set_active_tenant_if_absent(user_id, tenant_id)

    invitation_repository.set_status(
        tenant_id, invite["email"], invite.get("token", ""), "accepted"
    )
    publish_event(MemberAdded(tenant_id=tenant_id, user_id=user_id, role=role))
    logger.info("Invitation accepted", extra={"tenant_id": tenant_id, "user_id": user_id})

    return json_response({"tenantId": tenant_id, "role": role, "status": "accepted"})
