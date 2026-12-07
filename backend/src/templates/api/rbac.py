"""Authorization + audit helpers for the Templates Service API.

Permission enforcement maps each route to a ``templates:*`` permission checked
against the request context (``custom:permissions`` claim; admins bypass).
Publish endpoints are IAM (service-principal) only — JWT-authenticated users are
rejected. Audit entries are emitted via the structured logger (no secret values).

Named ``rbac`` (not ``auth``) so the Lambda-style bare import ``from rbac import
...`` used by route modules never collides with the unrelated ``auth`` domain
package on the test ``sys.path``.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.errors import TemplatePermissionError
from domain.partitions import (
    PLATFORM_TENANT_ID,
    is_reserved_tenant_id,
    is_service_write_only_partition,
)

from shared_utilities import get_current_context
from shared_utilities.request_context import RequestContext

logger = Logger(child=True)


def require_permission(permission: str) -> RequestContext:
    """Return the request context if it holds ``permission`` (admins bypass); else 403."""
    ctx = get_current_context()
    if not ctx.has_permission(permission):
        raise TemplatePermissionError(f"missing required permission: {permission}")
    return ctx


def require_partition_write(owner_tenant_id: str, ctx: RequestContext) -> None:
    """Refuse a caller that may not write catalog content to ``owner_tenant_id``.

    * ``TENANT#SYSTEM`` holds everything shipped in ``extensions/templates/`` and
      is **service-write-only** — the IAM publish routes and the deploy seeder.
      No JWT caller writes it, ever.
    * ``TENANT#PLATFORM`` holds platform-scope content authored inside the
      deployment and requires ``templates:admin``.
    * Any other partition must be the caller's own.

    ``ctx.is_service`` is compared ``is True`` rather than for truthiness: a
    tightening must engage only on an explicit boolean, or a mocked context would
    silently grant itself service authority over the shipped library.
    """
    if is_service_write_only_partition(owner_tenant_id):
        if ctx.is_service is True:
            return
        logger.warning(
            "Refused a non-service write to the shipped-content partition",
            extra={
                "owner_tenant_id": owner_tenant_id,
                "actor": ctx.user_id,
                "caller_tenant_id": ctx.tenant_id,
                "principal_type": ctx.principal_type,
            },
        )
        raise TemplatePermissionError(
            "the shipped template library is service-write-only; "
            "it is written by the publish routes and the deploy seeder"
        )

    if owner_tenant_id == PLATFORM_TENANT_ID:
        if not ctx.has_permission("templates:admin"):
            raise TemplatePermissionError("platform-scope templates require templates:admin")
        return

    if is_reserved_tenant_id(owner_tenant_id):
        # Belt and braces: a reserved id in unexpected casing is never a tenant.
        raise TemplatePermissionError(f"tenant id '{owner_tenant_id}' is reserved")

    # No admin exception: every caller passes the caller's own tenant, PLATFORM or
    # SYSTEM (``_load_visible`` and create), so another tenant is unreachable.
    # Refusing it outright keeps a future caller from turning a tenant admin's
    # ``*:*`` into a cross-tenant write.
    if owner_tenant_id != ctx.tenant_id:
        raise TemplatePermissionError("cannot write another tenant's templates")


def require_iam() -> RequestContext:
    """Allow only IAM/service-principal callers (no JWT users); else 403.

    Publish and hydrate are invoked by service principals via IAM SigV4 — never
    by end users. The discriminator is the **authorizer's own verdict**
    (``principal_type == "service"``, set only by the IAM strategy and never
    forwarded for a Cognito JWT), not context emptiness: since the registry change every
    service call carries an explicit ``X-Tenant-ID`` (the authorizer fails
    closed without one), so a service context is no longer empty — gating on
    "has a tenant" started refusing exactly the callers this gate exists to
    admit.

    It is *only* the verdict. The previous implementation also admitted a wholly empty
    context, for a pre-0.4 client generation that no longer exists — an escape hatch on a
    publish gate that passed anything arriving without a tenant or a user. And the
    absence of a ``user_id`` is not a service signal at all any more: a service acting on
    behalf of a user now carries that user's id, so the two facts have to be read
    separately (``principal_type`` says what carried the call, ``user_id`` says who it
    was for).
    """
    ctx = get_current_context()
    if getattr(ctx, "principal_type", "user") != "service":
        raise TemplatePermissionError("publish endpoints are restricted to the service principal")
    return ctx


#: Attributes never written to an audit record, whatever a caller passes.
#: Bodies can carry variable values, and a governance audit trail that quietly
#: becomes a secret store is worse than no audit trail.
_AUDIT_REDACTED = frozenset({"variables", "body", "secrets", "credentials", "token"})


#: Cap on an audited scalar list. A tenant allow list is the audited fact; a
#: five-thousand-entry one is a log flood, and the first entries plus a count is
#: enough for a human to recognise which decision this was.
_AUDIT_LIST_CAP = 25


def _audit_state(state: Any) -> Any:
    """Reduce a before/after snapshot to auditable scalars and scalar lists.

    Governance actions need *what changed*, not a verbatim payload dump: the
    record is read by humans after the fact and lives in logs, so it carries the
    changed fields and drops anything that could hold a secret.

    Flat lists of scalars are kept, and that distinction is load-bearing rather
    than a convenience. Per-tenant targeting *is* a list — dropping it records that
    the mode changed while discarding which tenants, so moving an allow list from
    ``[t-5]`` to ``[t-6]`` audits as an identical before and after, and the audit
    trail confirms nothing happened at the exact moment someone needs to know what
    did. Nested structures are still refused, because those are where an
    unreviewed payload (and therefore a secret) can hide.
    """
    if state is None:
        return None
    if hasattr(state, "model_dump"):
        state = state.model_dump(mode="json", exclude_none=True)
    if not isinstance(state, dict):
        return state

    reduced: dict[str, Any] = {}
    for key, value in state.items():
        if key in _AUDIT_REDACTED:
            continue
        if isinstance(value, dict):
            continue
        if isinstance(value, list):
            if any(isinstance(element, dict | list) for element in value):
                continue
            reduced[key] = value[:_AUDIT_LIST_CAP]
            if len(value) > _AUDIT_LIST_CAP:
                reduced[f"{key}_count"] = len(value)
            continue
        reduced[key] = value
    return reduced


def audit(
    action: str,
    ctx: RequestContext,
    *,
    before: Any = None,
    after: Any = None,
    **fields: Any,
) -> None:
    """Emit a structured audit record for a governance or authoring action.

    Captures actor and tenant; timestamp and correlation id come from the logger.
    ``before``/``after`` are optional and only meaningful for mutations — a create
    has no before, a read has neither — so they are omitted rather than logged as
    ``null``, which would imply an empty prior state.
    """
    record: dict[str, Any] = {
        "audit_action": action,
        "actor": ctx.user_id or "service-principal",
        "principal_type": ctx.principal_type,
        "tenant_id": ctx.tenant_id,
        **fields,
    }
    if before is not None:
        record["before"] = _audit_state(before)
    if after is not None:
        record["after"] = _audit_state(after)
    logger.info("templates.audit", extra=record)
