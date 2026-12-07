"""External SFN target registry routes — never free-form.

POST   /integrations/sfn-targets           — register a target (admin), optionally
                                             under a caller-chosen slug id
POST   /integrations/sfn-targets/ensure    — materialise a registration for a state
                                             machine already in THIS account
GET    /integrations/sfn-targets           — list registered targets
GET    /integrations/sfn-targets/candidates— list this account's state machines
GET    /integrations/sfn-targets/<id>      — read one target
DELETE /integrations/sfn-targets/<id>      — deactivate a target (admin)

Registered targets are the ONLY way the external-sfn-step node may
reference an external state machine: pipeline-edit rights never become
cross-account data-egress rights. Registration validates
the ARN shape and the account binding, failing closed with a distinct
error code. Every mutation emits an audit event.

IMPLICIT REGISTRATION, WITH REVOCATION AFTER THE FACT

``/ensure`` exists because requiring an administrator to pre-approve every machine
put the friction before the work rather than removing it: an author picked a target
from a dropdown that was empty until somebody else acted. The chosen posture is the
opposite — an author selects any state machine **in this account**, saving the
pipeline materialises the registration and the scoped IAM statement, and an
administrator revokes afterwards with the existing ``DELETE`` (which withdraws the
permission along with the row).

What that deliberately does NOT relax:

* **Same-account only.** ``/ensure`` resolves the id against
  ``states:ListStateMachines`` in this account, so a machine that is not here cannot
  be reached at all — the cross-account boundary is unchanged and still needs an
  admin ``POST`` with an explicitly supplied ``role_arn``.
* **Never free-form.** The caller supplies a slug id, never an ARN. The ARN is
  derived from a machine that already exists here.
* **Never an overwrite.** An id that already resolves is returned untouched. An
  explicitly registered target therefore keeps its ARN, its role and its
  administrator's intent even if a machine in the account happens to slug to the
  same id.
* **Per-machine scoping.** The invoker policy is still rebuilt from the registry,
  one statement per target, never ``*``.

"""

from __future__ import annotations

import os
import re
import uuid
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from domain.sfn_slug import (
    AmbiguousStateMachineNameError,
    resolve_unique,
    slugify_state_machine_name,
)
from handler import app, tracer
from infra.sfn_invoker_role import SfnInvokerRoleError, SfnInvokerRoleProvisioner
from infra.sfn_target_repository import (
    SfnTargetConflictError,
    SfnTargetNotFoundError,
    SfnTargetRepository,
)
from pydantic import Field

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
    publish_detail,
)
from shared_utilities.models import BaseRequest

logger = Logger(child=True)

_STATE_MACHINE_ARN_RE = re.compile(
    r"^arn:aws:states:[a-z0-9-]+:(\d{12}):stateMachine:[A-Za-z0-9_-]+$"
)
_ROLE_ARN_RE = re.compile(r"^arn:aws:iam::(\d{12}):role/[\w+=,.@/-]+$")
_ACCOUNT_ID_RE = re.compile(r"^\d{12}$")
#: A caller-chosen ``target_id`` must be a slug: lowercase alphanumeric groups
#: joined by single hyphens. It becomes the last segment of the partition key
#: (``TENANT#{tenant}#SFN_TARGET#{targetId}``) and travels in a URL path, so `#`,
#: whitespace, leading/trailing hyphens and doubled hyphens are all excluded
#: rather than escaped.
_TARGET_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_repository: SfnTargetRepository | None = None
_provisioner: SfnInvokerRoleProvisioner | None = None
_sfn_client: Any = None


def _get_repository() -> SfnTargetRepository:
    global _repository  # noqa: PLW0603 — lazy module singleton
    if _repository is None:
        _repository = SfnTargetRepository()
    return _repository


def _get_provisioner() -> SfnInvokerRoleProvisioner:
    """Lazy IAM provisioner for the invoker role.

    ``STACK_PREFIX`` is already on this Lambda; ``AWS_ACCOUNT_ID`` is derived from
    the execution ARN so nothing new has to be plumbed through the construct.
    """
    global _provisioner  # noqa: PLW0603 — lazy module singleton
    if _provisioner is None:
        _provisioner = SfnInvokerRoleProvisioner(
            stack_prefix=os.environ["STACK_PREFIX"],
            account_id=_account_id(),
            # Attached at role creation; the IAM grant's iam:PermissionsBoundary
            # condition requires it, so a deployment missing the env var fails the
            # create closed rather than minting an uncapped role.
            permissions_boundary_arn=os.environ.get("EXT_SFN_INVOKER_BOUNDARY_ARN") or None,
        )
    return _provisioner


def _ensure_invoker_role(tenant_id: str) -> str:
    """Create the invoker role if absent and RECORD it for teardown.

    The role is a per-deployment singleton (``{stack_prefix}-ext-sfn-invoker``)
    created by application code, so CloudFormation does not own it and
    ``cdk destroy`` cannot delete it. That matters more here than for most
    runtime resources because the role carries
    ``EXT_SFN_INVOKER_BOUNDARY_ARN`` as a permissions BOUNDARY, and that boundary
    is a CloudFormation-managed ``iam.ManagedPolicy``. IAM will not delete a
    policy still in use as a boundary, so an unregistered invoker role does not
    merely leak — it makes the IntegrationService stack undeletable, with a
    ``DeleteConflict`` on a policy whose blocking entity nothing reports.

    Registering it here means the DeprovisionStack sweeper clears the boundary
    and deletes the role before CloudFormation reaches the policy.

    Every ``ensure_role`` call site goes through this wrapper so the role cannot
    be created without also being recorded. Registration is best-effort and never
    fails the request: ``ensure_role`` is itself idempotent, and a re-save
    re-attempts the registration.

    One row is written per tenant that touches the singleton. That is deliberate
    rather than deduplicated — the sweeper's delete is idempotent, so extra rows
    cost one already-absent delete each, whereas coordinating a single owning
    tenant would need a lock this path does not have.
    """
    role_arn = _get_provisioner().ensure_role()
    _register_invoker_role(tenant_id=tenant_id, role_arn=role_arn)
    return role_arn


def _register_invoker_role(*, tenant_id: str, role_arn: str) -> None:
    """Record the invoker role in the runtime registry (best-effort)."""
    table_name = os.environ.get("INTEGRATIONS_TABLE_NAME", "")
    if not table_name or not role_arn:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=table_name).register(
            tenant_id=tenant_id,
            service="integrations",
            resource_type=ResourceType.IAM_ROLE,
            physical_id=role_arn.split("/")[-1],
            arn=role_arn,
            account_id=_account_id(),
            # The sweeper clears the boundary before deleting the role; without
            # this the CloudFormation-owned boundary policy stays in use.
            permissions_boundary_arn=os.environ.get("EXT_SFN_INVOKER_BOUNDARY_ARN", ""),
        )
    except Exception:  # noqa: BLE001 — registration must never fail the request
        logger.exception(
            "Could not record the external SFN invoker role for teardown",
            extra={"role_arn": role_arn, "tenant_id": tenant_id},
        )


def _get_sfn_client() -> Any:
    global _sfn_client  # noqa: PLW0603 — lazy module singleton
    if _sfn_client is None:
        _sfn_client = boto3.client("stepfunctions")
    return _sfn_client


def _account_id() -> str:
    """This account's id, taken from the invoked function ARN.

    ``arn:aws:lambda:{region}:{account}:function:{name}`` — index 4. Preferred over
    an STS call (one less round trip on a cold start) and over a new env var.
    """
    ctx = getattr(app, "lambda_context", None)
    arn = getattr(ctx, "invoked_function_arn", "") or ""
    parts = arn.split(":")
    if len(parts) > 4 and parts[4]:
        return parts[4]
    # Local/unit contexts have no Lambda ARN.
    return os.environ.get("ACCOUNT_ID", "")


class RegisterSfnTargetRequest(BaseRequest):
    """Request body for POST /integrations/sfn-targets."""

    name: str = Field(..., min_length=1, max_length=128)
    account_id: str = Field(..., description="AWS account id owning the state machine")
    state_machine_arn: str = Field(..., description="ARN of the external state machine")
    #: Invocation role Media Lake assumes. Optional: omitted, the platform creates
    #: and maintains its own ``{prefix}-{env}-ext-sfn-invoker`` role and uses that.
    #: Supplying one still wins, so an operator running a bespoke role — a wider
    #: trust policy, a cross-account principal — is not forced onto the managed one.
    role_arn: str | None = Field(
        default=None,
        description=(
            "Invocation role Media Lake assumes. Omit to have the platform provision "
            "and maintain one."
        ),
    )
    description: str = Field(default="", max_length=512)
    #: Optional stable registration id. Omitted, one is generated.
    #:
    #: A node references its target by THIS id (``target_registration_id``), so a
    #: generated uuid4 means a shipped preset or template body — which must name the
    #: id at authoring time, before any environment exists — can never resolve, and
    #: every installation has to re-point the node by hand. Accepting a caller id
    #: makes a shipped default satisfiable through the supported route instead of
    #: only by writing the registry row out of band.
    #:
    #: Safe to let the caller choose: the route is admin-gated, ids are partitioned
    #: per tenant, and ``create`` is conditional on ``attribute_not_exists(PK)``, so
    #: a chosen id can collide but never overwrite.
    target_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Stable registration id (slug). Omit to have one generated.",
    )


def _validate_target(body: RegisterSfnTargetRequest) -> str | None:
    """Pre-flight validation — fail closed with a distinct error message.

    Checks the ARNs are well-formed and both live in the named account.
    Returns the failure reason, or None when valid.
    """
    if body.target_id is not None and not _TARGET_ID_RE.match(body.target_id):
        return (
            "target_id must be a slug: lowercase letters and digits joined by single "
            "hyphens (e.g. 'speech-diarization')"
        )
    if not _ACCOUNT_ID_RE.match(body.account_id):
        return "account_id must be a 12-digit AWS account id"
    sm_match = _STATE_MACHINE_ARN_RE.match(body.state_machine_arn)
    if not sm_match:
        return "state_machine_arn is not a well-formed Step Functions state machine ARN"
    if sm_match.group(1) != body.account_id:
        return "state_machine_arn is not in the named account"
    # Only when supplied. An omitted role_arn is a request for the platform-managed
    # role, whose ARN this service builds itself and therefore never has to validate.
    if body.role_arn is not None:
        role_match = _ROLE_ARN_RE.match(body.role_arn)
        if not role_match:
            return "role_arn is not a well-formed IAM role ARN"
        if role_match.group(1) != body.account_id:
            return "role_arn is not in the named account"
    return None


def _emit_audit(action: str, tenant_id: str, user_id: str, target: dict) -> None:
    """Emit an audit event for a registry mutation (best-effort)."""
    try:
        publish_detail(
            "media-lake.integrations",
            "SfnTargetRegistryMutated",
            {
                "action": action,
                "tenant_id": tenant_id,
                "user_id": user_id,
                "target_id": target.get("target_id", ""),
                "name": target.get("name", ""),
                "account_id": target.get("account_id", ""),
                "timestamp": datetime.now(UTC).isoformat(),
            },
            tenant_id=tenant_id,
        )
    except Exception:  # noqa: BLE001 — audit must not fail the action
        logger.exception("Failed to emit SFN target audit event")


def _sync_invoker_policy(tenant_id: str) -> None:
    """Point the invoker role at exactly the registry's ACTIVE targets — ALL tenants'.

    Derived from the registry rather than patched, so the registry stays the single
    source of truth and a partial failure cannot leave a statement behind.

    Derived from the WHOLE registry, not the mutating tenant's slice: the
    ``{prefix}-{env}-ext-sfn-invoker`` role is per-deployment, so a rebuild from
    ``list_by_tenant`` would delete every other tenant's statements on each
    mutation — and the policy outright when the mutating tenant deactivates its
    last target. ``tenant_id`` is kept for log context only.

    Never raises. The registration itself has already succeeded and is the
    authoritative record; a failure here leaves the role short of a permission,
    which surfaces as an AccessDenied the operator can retry by re-saving — far
    better than failing a write that already landed and leaving the caller unsure
    what exists.
    """
    try:
        active = [
            str(t.get("state_machine_arn", ""))
            for t in _get_repository().list_all()
            if str(t.get("status", "")) == "active" and t.get("state_machine_arn")
        ]
        provisioner = _get_provisioner()
        _ensure_invoker_role(tenant_id)
        provisioner.sync_targets(active)
    except (SfnInvokerRoleError, Exception):  # noqa: BLE001 — see the docstring
        logger.exception(
            "Could not sync the external SFN invoker policy; the registration stands",
            extra={"tenant_id": tenant_id},
        )


def _list_account_state_machines() -> list[dict[str, str]]:
    """EXTERNAL state machines in this account and region: ``[{arn, name, type}]``.

    Media Lake's own machines are excluded. A target is defined as a state machine
    "in the tenant's own AWS account (**not managed by Media Lake**)", and every
    platform-managed machine is named ``{resource_prefix}-{environment}-*`` by
    ``constants.py`` — so the naming convention we already enforce is the filter, and
    it needs no tagging discipline from anyone.

    This is not cosmetic. Without it the picker would offer Media Lake's own state
    machines (every ``{prefix}-{env}-pipeline-*`` orchestrator, plus the
    ``schema-migration``, ``templates-import``, ``templates-rollback``, ``validation``
    and ``satellite-region-manager`` machines) alongside real targets. Selecting
    one would have granted a pipeline ``StartExecution`` on a platform state machine and
    let it invoke that machine with arbitrary input — and it would have looked like an
    ordinary choice in a dropdown.

    Applied here rather than in the route so ``/candidates`` and ``/ensure`` cannot
    disagree: an id an author could not have been offered must also be one ``/ensure``
    refuses to materialise.

    Raises whatever boto3 raises; each caller decides how to surface it, because a
    listing failure means "no picker" in one place and "cannot register" in another.
    """
    own_prefix = f"{os.environ.get('STACK_PREFIX', '')}-"
    machines: list[dict[str, str]] = []
    paginator = _get_sfn_client().get_paginator("list_state_machines")
    for page in paginator.paginate():
        for sm in page.get("stateMachines", []):
            name = str(sm.get("name", ""))
            # A missing STACK_PREFIX would make `own_prefix` a bare "-" and filter
            # nothing rather than everything: fail open on discovery, because the
            # registration itself is still gated and an empty picker is a worse
            # failure mode than a long one.
            if len(own_prefix) > 1 and name.startswith(own_prefix):
                continue
            machines.append(
                {
                    "state_machine_arn": str(sm.get("stateMachineArn", "")),
                    "name": name,
                    "type": str(sm.get("type", "")),
                }
            )
    return machines


@app.get("/integrations/sfn-targets/candidates")
@tracer.capture_method
def list_sfn_target_candidates():
    """List this account's state machines so nobody ever types an ARN.

    Each candidate carries the ``target_id`` it WOULD be registered under — the slug
    of its name — so the node picker can store that id directly and the author never
    handles an ARN. Already-registered machines are marked rather than filtered out:
    seeing that a machine is connected, and under which id, is the answer to "why
    can't I add this?", and hiding it turns that into a hunt.

    Readable by an admin **or** by an internal service principal. The service case is
    the node-config picker: the nodes service performs this read over SigV4 on the
    author's behalf, which is what keeps an author from needing ``integrations:*`` of
    their own. Following ``get_sfn_target``, which already trusts the same caller
    with strictly more (the full record, ARNs included).

    Declared BEFORE ``/integrations/sfn-targets/<target_id>`` so ``candidates`` is
    never read as a target id. Powertools matches static routes first, but relying on
    that silently would make the ordering here look incidental.
    """
    ctx = get_current_context()
    is_internal_service = getattr(ctx, "principal_type", "user") == "service"
    if not (ctx.is_admin or is_internal_service):
        return error_response(
            status_code=403,
            code="ADMIN_REQUIRED",
            message="Listing external state machines requires admin privileges",
        )

    registered = {
        str(t.get("state_machine_arn", "")): str(t.get("target_id", ""))
        for t in _get_repository().list_by_tenant(ctx.tenant_id)
    }

    try:
        machines = _list_account_state_machines()
    except Exception as exc:  # noqa: BLE001 — surfaced as a clean 502
        logger.exception("Could not list state machines")
        return error_response(
            status_code=502,
            code="SFN_LIST_FAILED",
            message=f"Could not list state machines in this account: {exc}",
        )

    # Names are unique per account+region, so a duplicate slug means two names that
    # differ only in separators. Such a candidate is offered but NOT given a
    # target_id: /ensure would refuse it anyway, and handing the picker an id that
    # cannot be materialised would move the failure to deploy time.
    slug_counts: dict[str, int] = {}
    for machine in machines:
        slug = slugify_state_machine_name(machine["name"])
        if slug:
            slug_counts[slug] = slug_counts.get(slug, 0) + 1

    candidates: list[dict[str, str]] = []
    for machine in machines:
        slug = slugify_state_machine_name(machine["name"])
        ambiguous = bool(slug) and slug_counts.get(slug, 0) > 1
        candidates.append(
            {
                **machine,
                "target_id": "" if (not slug or ambiguous) else slug,
                "registered_as": registered.get(machine["state_machine_arn"], ""),
                "ambiguous_name": ambiguous,
            }
        )

    candidates.sort(key=lambda m: m["name"].lower())
    return json_response(data={"candidates": candidates})


@app.post("/integrations/sfn-targets")
@tracer.capture_method
def register_sfn_target():
    """Register an external SFN target (admin only)."""
    ctx = get_current_context()
    if not ctx.is_admin:
        return error_response(
            status_code=403,
            code="ADMIN_REQUIRED",
            message="Registering external state machine targets requires admin privileges",
        )

    body = parse_request_body(app, RegisterSfnTargetRequest)

    reason = _validate_target(body)
    if reason:
        return error_response(
            status_code=400,
            code="SFN_TARGET_VALIDATION_FAILED",
            message=reason,
        )

    # An omitted role_arn means "use the platform's own invoker role", which is
    # created here if it does not exist yet. This is the step that removes the manual
    # IAM work; supplying one still wins, so an operator with a bespoke role — a
    # wider trust policy, a cross-account principal — keeps working untouched.
    role_arn = body.role_arn
    if not role_arn:
        try:
            role_arn = _ensure_invoker_role(ctx.tenant_id)
        except SfnInvokerRoleError as exc:
            return error_response(
                status_code=502,
                code="SFN_INVOKER_ROLE_FAILED",
                message=(
                    f"Could not provision the invoker role: {exc}. Supply role_arn to "
                    "use a role you manage instead."
                ),
            )

    now = datetime.now(UTC).isoformat()
    target = {
        "tenant_id": ctx.tenant_id,
        "target_id": body.target_id or str(uuid.uuid4()),
        "name": body.name,
        "account_id": body.account_id,
        "state_machine_arn": body.state_machine_arn,
        "role_arn": role_arn,
        "description": body.description,
        "status": "active",
        # An administrator decided this one deliberately. The distinction is what
        # makes after-the-fact revocation reviewable: an admin auditing the registry
        # needs to see which rows they approved and which ones a pipeline save
        # materialised on its own.
        "registration_mode": "explicit",
        "created_by": ctx.user_id,
        "created_at": now,
        "updated_at": now,
    }

    try:
        _get_repository().create(target)
    except SfnTargetConflictError:
        # The condition guards the PARTITION KEY, so the collision is always on the
        # id — naming the display name instead sent a caller who supplied an explicit
        # `target_id` looking at the wrong field.
        return error_response(
            status_code=409,
            code="SFN_TARGET_CONFLICT",
            message=f"SFN target already exists: {target['target_id']}",
        )

    # After the row exists, so the policy is derived from a registry that already
    # includes this target.
    _sync_invoker_policy(ctx.tenant_id)

    _emit_audit("register", ctx.tenant_id, ctx.user_id, target)
    return json_response(data=target, status_code=201)


class EnsureSfnTargetRequest(BaseRequest):
    """Request body for POST /integrations/sfn-targets/ensure."""

    #: The registration id the node stores. Resolved against the account's state
    #: machine names by slug, so it is also how the caller names the machine.
    target_id: str = Field(..., min_length=1, max_length=64)
    #: Optional, and only ever a cross-check. When supplied it must match the name
    #: the id resolves to, which turns a slug collision introduced *after* the author
    #: chose their target into a refusal instead of a silent re-point.
    state_machine_name: str | None = Field(default=None, max_length=128)


@app.post("/integrations/sfn-targets/ensure")
@tracer.capture_method
def ensure_sfn_target():
    """Materialise a registration for a state machine already in this account.

    This is the implicit-registry path: an author picks a machine by name, the save
    lands here, and the registration plus its scoped IAM statement come into being
    without an administrator having pre-approved that machine. Revocation is the
    administrator's lever, after the fact, via ``DELETE`` — which withdraws the
    permission along with the row.

    Callable by an admin or an internal service principal (the deploy worker). It is
    NOT open to a human non-admin: a JWT holder reaching this directly would be
    registering targets outside any pipeline, which is the admin ``POST`` route's job.

    **Idempotent, and never an overwrite.** An id that already resolves is returned
    as-is with ``created: false`` and nothing is written — not the row, not the
    policy. That is what protects an explicitly registered target: its ARN, its role
    and its administrator's intent survive even if some machine in the account
    happens to slug to the same id.
    """
    ctx = get_current_context()
    is_internal_service = getattr(ctx, "principal_type", "user") == "service"
    if not (ctx.is_admin or is_internal_service):
        return error_response(
            status_code=403,
            code="ADMIN_REQUIRED",
            message=(
                "Ensuring an external state machine registration requires admin "
                "privileges or an internal service principal"
            ),
        )

    body = parse_request_body(app, EnsureSfnTargetRequest)

    if not _TARGET_ID_RE.match(body.target_id):
        return error_response(
            status_code=400,
            code="SFN_TARGET_VALIDATION_FAILED",
            message=(
                "target_id must be a slug: lowercase letters and digits joined by "
                "single hyphens (e.g. 'speech-diarization')"
            ),
        )

    repo = _get_repository()
    existing = repo.get_by_id(ctx.tenant_id, body.target_id)
    if existing:
        # Already registered — including the deactivated case. Reactivating here would
        # let a pipeline save undo an administrator's revocation, which is the one
        # thing the revocation lever must be able to outlast.
        return json_response(
            data={**existing, "created": False},
        )

    try:
        machines = _list_account_state_machines()
    except Exception as exc:  # noqa: BLE001 — surfaced as a clean 502
        logger.exception("Could not list state machines")
        return error_response(
            status_code=502,
            code="SFN_LIST_FAILED",
            message=f"Could not list state machines in this account: {exc}",
        )

    by_name = {m["name"]: m for m in machines}
    try:
        resolved_name = resolve_unique(body.target_id, list(by_name))
    except AmbiguousStateMachineNameError as exc:
        return error_response(
            status_code=409,
            code="SFN_TARGET_AMBIGUOUS",
            message=str(exc),
        )

    if not resolved_name:
        return error_response(
            status_code=404,
            code="SFN_TARGET_NOT_FOUND",
            message=(
                f"No state machine in this account has the name {body.target_id!r} "
                "(compared by slug). Either the machine does not exist here, or the "
                "target was registered explicitly elsewhere — cross-account targets "
                "must be registered by an administrator with an explicit role_arn."
            ),
        )

    if body.state_machine_name and body.state_machine_name != resolved_name:
        return error_response(
            status_code=409,
            code="SFN_TARGET_NAME_MISMATCH",
            message=(
                f"target_id {body.target_id!r} resolves to {resolved_name!r}, not to "
                f"{body.state_machine_name!r}. Refusing to point the target at a "
                "different state machine than the caller named."
            ),
        )

    machine = by_name[resolved_name]

    try:
        role_arn = _ensure_invoker_role(ctx.tenant_id)
    except SfnInvokerRoleError as exc:
        return error_response(
            status_code=502,
            code="SFN_INVOKER_ROLE_FAILED",
            message=f"Could not provision the invoker role: {exc}",
        )

    now = datetime.now(UTC).isoformat()
    target = {
        "tenant_id": ctx.tenant_id,
        "target_id": body.target_id,
        "name": resolved_name,
        "account_id": _account_id(),
        "state_machine_arn": machine["state_machine_arn"],
        "role_arn": role_arn,
        "description": (
            "Registered automatically when a pipeline selected this state machine. "
            "Revoke with DELETE to withdraw the invoke permission."
        ),
        "status": "active",
        #: Distinguishes "a pipeline save created this" from "an admin approved this",
        #: which is the whole basis on which an admin reviews and revokes later.
        "registration_mode": "implicit",
        "created_by": ctx.user_id,
        "created_at": now,
        "updated_at": now,
    }

    try:
        repo.create(target)
    except SfnTargetConflictError:
        # Lost a race with a concurrent ensure for the same id. The winner wrote the
        # same derived row, so the caller's intent is satisfied either way.
        current = repo.get_by_id(ctx.tenant_id, body.target_id) or target
        return json_response(data={**current, "created": False})

    _sync_invoker_policy(ctx.tenant_id)
    _emit_audit("ensure", ctx.tenant_id, ctx.user_id, target)
    return json_response(data={**target, "created": True}, status_code=201)


@app.get("/integrations/sfn-targets")
@tracer.capture_method
def list_sfn_targets():
    """List registered SFN targets for the tenant.

    Raw ARNs are admin-only surface: non-admin readers (the node config
    picker) receive id/name/status only — never the ARN.
    """
    ctx = get_current_context()
    targets = _get_repository().list_by_tenant(ctx.tenant_id)
    if not ctx.is_admin:
        targets = [
            {
                "target_id": t.get("target_id", ""),
                "name": t.get("name", ""),
                "status": t.get("status", ""),
                "description": t.get("description", ""),
            }
            for t in targets
        ]
    return json_response(data={"targets": targets})


@app.get("/integrations/sfn-targets/<target_id>")
@tracer.capture_method
def get_sfn_target(target_id: str):
    """Read one registered SFN target.

    Raw ARNs (``state_machine_arn`` / ``role_arn``) are a privileged surface:
    non-admin *human* readers (the node config picker) get id/name/status only.
    The **internal service caller** (``principal_type == "service"``
    — the ``external-sfn-step`` node resolving its target via SigV4 to invoke it) must receive the FULL record; it authenticated via IAM and passed the
    ``integrations:read`` capability gate, and cannot start the external machine
    without the ARNs. Redaction therefore targets non-admin humans, not the
    trusted machine consumer.
    """
    ctx = get_current_context()
    target = _get_repository().get_by_id(ctx.tenant_id, target_id)
    if not target:
        return error_response(
            status_code=404,
            code="SFN_TARGET_NOT_FOUND",
            message=f"SFN target not found: {target_id}",
        )
    is_internal_service = getattr(ctx, "principal_type", "user") == "service"
    if not (ctx.is_admin or is_internal_service):
        target = {
            "target_id": target.get("target_id", ""),
            "name": target.get("name", ""),
            "status": target.get("status", ""),
            "description": target.get("description", ""),
        }
    return json_response(data=target)


@app.delete("/integrations/sfn-targets/<target_id>")
@tracer.capture_method
def deactivate_sfn_target(target_id: str):
    """Deactivate a registered SFN target (admin only).

    Deactivation blocks NEW deploys referencing the target; already-deployed
    pipelines keep running (surfaced, never silently broken mid-flight).
    """
    ctx = get_current_context()
    if not ctx.is_admin:
        return error_response(
            status_code=403,
            code="ADMIN_REQUIRED",
            message="Deactivating external state machine targets requires admin privileges",
        )

    repo = _get_repository()
    target = repo.get_by_id(ctx.tenant_id, target_id)
    if not target:
        return error_response(
            status_code=404,
            code="SFN_TARGET_NOT_FOUND",
            message=f"SFN target not found: {target_id}",
        )

    try:
        repo.deactivate(ctx.tenant_id, target_id)
    except SfnTargetNotFoundError:
        return error_response(
            status_code=404,
            code="SFN_TARGET_NOT_FOUND",
            message=f"SFN target not found: {target_id}",
        )

    # Withdraw the permission along with the registration: a deactivated target must
    # not remain startable just because the role still names it.
    _sync_invoker_policy(ctx.tenant_id)

    _emit_audit("deactivate", ctx.tenant_id, ctx.user_id, target)
    return json_response(
        data={
            "target_id": target_id,
            "status": "inactive",
            # Blast-radius listing: pipelines referencing this target keep
            # running but can no longer be re-deployed. The pipelines service
            # owns the definition store, so referencing pipelines are surfaced
            # there (deploy-time validation rejects inactive targets).
            "note": "Existing deployed pipelines keep running; new deploys referencing this target are blocked",
        }
    )
