"""Resolution Worker — pre-computes principal permissions on PS changes.

Triggered by EventBridge events:
  - PermissionSetCreated / PermissionSetUpdated / PermissionSetDeleted
  - TeamPermissionSetAssigned / TeamPermissionSetUnassigned
  - PrincipalPermissionSetAssigned / PrincipalPermissionSetUnassigned
from source media-lake.permissions.

Despite the legacy module/Lambda name (``resolve_team_permissions``), this
worker is subject-type-agnostic: a permission-set lifecycle
event fans out to every **principal** (USER **and** TEAM) assigned that set
(previously teams only), while a principal-assignment event
recomputes the single affected principal (USER or TEAM). The CDK Lambda
entry/construct id keeps the historical name to avoid a wiring change.
"""

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

try:
    from shared_utilities.permissions import normalize_scopes
except ImportError:  # pragma: no cover - resilience against shared-layer version skew

    def normalize_scopes(scopes):
        """Fallback when the shared layer predates ``normalize_scopes``."""
        return sorted({s for s in scopes if s and ":" in s})


logger = Logger()
tracer = Tracer()
metrics = Metrics()

PERMISSIONS_TABLE_NAME = os.environ.get("PERMISSIONS_TABLE_NAME", "")

# NOTE: resolved items are intentionally TTL-less (durable projections,
# recomputed event-driven). A TTL here once caused silent permission loss:
# DynamoDB collected the item ~1h after the last permission event and every
# token minted afterwards carried no custom:permissions — with no recompute
# trigger until the next unrelated permission-set change.


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """EventBridge-triggered handler that recomputes principal permissions.

    Two shapes of event are handled:

    * **Principal-assignment** events (``PrincipalPermissionSetAssigned`` /
      ``...Unassigned``) carry ``principal_type`` + ``principal_id`` — recompute
      exactly that one principal (USER or TEAM). This is the
      path that materializes a user's own ``RESOLVED_PERMISSIONS`` item.
    * **Permission-set lifecycle** events (create/update/delete — incl. restore,
      which now emits ``PermissionSetUpdated`` — and the
      legacy ``TeamPermissionSetAssigned/Unassigned``) carry only
      ``permission_set_id`` — fan out to every **principal** (USER + TEAM)
      assigned that set.
    """
    detail = event.get("detail", {})
    tenant_id = detail.get("tenant_id", "")

    if not tenant_id:
        logger.warning("Missing tenant_id in event detail")
        return

    principal_type = detail.get("principal_type", "")
    principal_id = detail.get("principal_id", "")

    # Principal-assignment event → recompute just that principal.
    if principal_type and principal_id:
        resolve_principal(_repo(), tenant_id, principal_type, principal_id)
        return

    # Permission-set lifecycle event → fan out to every assigned principal
    # (USER + TEAM), recomputing each principal's RESOLVED_PERMISSIONS.
    ps_id = detail.get("permission_set_id", "")
    if not ps_id:
        # A routed event we cannot act on lands here — most commonly a
        # media-lake.teams / media-lake.users event whose payload carries
        # team_id / user_id (NOT the principal_type/principal_id/permission_set_id
        # this worker branches on). Do NOT silently no-op (that
        # is a false coverage guarantee — "deployed ≠ enforcing"). Emit an
        # observable CloudWatch metric alongside the warning so a routed-but-
        # unhandled event is visible, never masquerading as a clean success.
        metrics.add_metric(name="UnhandledRoutedEvent", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Routed event carried no permission_set_id and no principal_type/id — "
            "worker is inert-by-design on this payload",
            extra={
                "event_source": event.get("source", ""),
                "detail_type": event.get("detail-type", ""),
            },
        )
        return

    resolve_principals_for_permission_set(tenant_id, ps_id)


def _repo() -> Any:
    """Construct the permissions repository (lazy import keeps the domain pure)."""
    from infra.repositories import PermissionsRepository

    return PermissionsRepository(PERMISSIONS_TABLE_NAME)


@tracer.capture_method
def resolve_principals_for_permission_set(tenant_id: str, ps_id: str) -> None:
    """Find every principal (USER + TEAM) assigned the changed PS and recompute.

    Close the fan-out gap. A permission-set lifecycle event
    (update / archive / restore) carries only ``permission_set_id``, so the
    worker must fan out to **all** principals holding that set. Before this
    story only TEAM principals were recomputed, so a directly-assigned USER
    (user-direct assignment) whose set was edited/archived/
    restored kept a **stale** ``RESOLVED_PERMISSIONS`` item until its 1 h TTL
    silently expired — the change never reached their token.

    Both passes delegate to the subject-agnostic ``resolve_principal`` (via
    ``resolve_team`` for TEAM, which is byte-behaviour-identical to before), so
    the recompute logic is reused verbatim; the only change is *which* principals
    the lifecycle branch iterates. ``query_principals_for_permission_set(...,
    "USER")`` already exists (repositories.py) — we simply also call it.
    """
    repo = _repo()

    # GSI2 query: find all teams assigned this permission set (unchanged path).
    teams = repo.query_teams_for_permission_set(tenant_id, ps_id)
    # GSI2 query: find all USERS directly assigned this permission set (new).
    users = repo.query_principals_for_permission_set(tenant_id, ps_id, "USER")
    # Roles (viewer/editor/admin) hold a set like any principal; a change to it
    # must reach every member with that role.
    roles = repo.query_principals_for_permission_set(tenant_id, ps_id, "ROLE")
    logger.info(
        "Found principals for permission set",
        extra={
            "team_count": len(teams),
            "user_count": len(users),
            "role_count": len(roles),
            "ps_id": ps_id,
        },
    )

    for team_name in teams:
        resolve_team(repo, tenant_id, team_name)
    for user_id in users:
        resolve_principal(repo, tenant_id, "USER", user_id)
    for role in roles:
        resolve_principal(repo, tenant_id, "ROLE", role)


@tracer.capture_method
def resolve_principal(repo: Any, tenant_id: str, principal_type: str, principal_id: str) -> None:
    """Recompute resolved permissions for a single principal (USER or TEAM).

    Subject-type-agnostic core: queries the principal's PS assignments, batch
    loads the sets, runs the pure ``compute_resolved_permissions`` (union allows
    − denies, skip archived, normalize), and writes the principal's
    ``RESOLVED_PERMISSIONS`` item. For USER this materializes the item the token
    path unions in; for TEAM it is byte-identical to before.
    """
    ps_ids = repo.query_principal_assignments(tenant_id, principal_type, principal_id)

    if not ps_ids:
        # No assignments — write empty resolved permissions (durable, no TTL:
        # see put_principal_resolved_permissions — an expiring item silently
        # strips custom:permissions from every token minted after expiry, with
        # no recompute path until the next unrelated permission event).
        repo.put_principal_resolved_permissions(tenant_id, principal_type, principal_id, [], [])
        logger.info(
            "Wrote empty resolved permissions",
            extra={"principal_type": principal_type, "principal_id": principal_id},
        )
        return

    # Batch-load all permission sets, union allows, subtract denies.
    permission_sets = repo.batch_get_permission_sets(tenant_id, ps_ids)
    resolved = compute_resolved_permissions(permission_sets)

    source_ids = [ps.permission_set_id for ps in permission_sets]
    repo.put_principal_resolved_permissions(
        tenant_id, principal_type, principal_id, resolved, source_ids
    )
    logger.info(
        "Wrote resolved permissions",
        extra={
            "principal_type": principal_type,
            "principal_id": principal_id,
            "permission_count": len(resolved),
        },
    )


@tracer.capture_method
def resolve_team(repo: Any, tenant_id: str, team_name: str) -> None:
    """Recompute resolved permissions for a single team (delegates to principal)."""
    resolve_principal(repo, tenant_id, "TEAM", team_name)


def compute_resolved_permissions(permission_sets: list) -> list[str]:
    """Union allows, subtract denies, wildcard-normalize, return sorted list.

    This is a pure function — idempotent, same inputs produce same output.
    Archived permission sets are excluded from resolution. The result is
    **wildcard-collapsed** (``normalize_scopes``) so the materialized
    ``RESOLVED_PERMISSIONS`` item is already minimal: this is the "normalize at
    write time" path. The collapse runs here (off the login critical path), not
    in the pre-token Lambda. The pre-token Lambda still applies a final collapse
    after unioning multiple teams, since a cross-team union can newly satisfy a
    wildcard.
    """
    allows: set[str] = set()
    denies: set[str] = set()

    for ps in permission_sets:
        # Skip archived permission sets
        if hasattr(ps, "status") and ps.status.value == "archived":
            continue
        for key, allowed in ps.permissions.items():
            if allowed:
                allows.add(key)
            else:
                denies.add(key)

    return normalize_scopes(allows - denies)
