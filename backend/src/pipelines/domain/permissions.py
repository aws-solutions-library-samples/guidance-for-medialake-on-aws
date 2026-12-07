"""Pipeline permission model — pure Python, no AWS imports.

Defines the pipeline permissions and the static role→permission mapping.
Designed for transparent V1.1 AVP/Cedar swap.

"""

from __future__ import annotations

from enum import StrEnum


class PipelinePermission(StrEnum):
    """The pipeline permissions.

    Reconciliation: these values are the canonical,
    registry-valid capability strings from the shared capability grammar
    (``resource[.subresource]:action``, split on the first colon). Before 3.1
    they used a singular ``pipeline`` resource that is NOT in ``RESOURCES``, plus
    hyphenated (``manage-aliases``, ``view-costs``) and double-colon
    (``pipeline:circuits:manage``) forms that ``validate_permission_string``
    rejects — making them un-authorable via ``GET /permissions/registry``. Each
    now maps to a registered ``pipelines[.<sub>]:<action>`` form. This is a
    vocabulary alignment only; the role→permission map semantics are unchanged.
    """

    READ = "pipelines:read"
    #: Reads raw execution log CONTENT, distinct from ``READ`` (status/timing
    #: metadata). Log lines can disclose payload detail a metadata read never
    #: exposes, so log access is grantable independently. Because
    #: ``permission_granted`` matches actions exactly, holding ``pipelines:read``
    #: does NOT satisfy this — that separation is the point.
    READ_LOGS = "pipelines:read_logs"
    CREATE = "pipelines:create"
    UPDATE = "pipelines:update"
    DELETE = "pipelines:delete"
    EXECUTE = "pipelines:execute"
    MANAGE_ALIASES = "pipelines.aliases:manage"
    VIEW_COSTS = "pipelines.costs:read"
    CIRCUITS_MANAGE = "pipelines.circuits:manage"


class PipelineRole(StrEnum):
    """Roles that map to pipeline permissions."""

    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"


# ---------------------------------------------------------------------------
# Static role → permission mapping
# ---------------------------------------------------------------------------

ROLE_PERMISSIONS: dict[PipelineRole, frozenset[PipelinePermission]] = {
    PipelineRole.ADMIN: frozenset(PipelinePermission),
    PipelineRole.EDITOR: frozenset(
        {
            PipelinePermission.READ,
            # An Editor debugs the pipelines they build, so log content is part
            # of the job. A Viewer deliberately does not get it.
            PipelinePermission.READ_LOGS,
            PipelinePermission.CREATE,
            PipelinePermission.UPDATE,
            PipelinePermission.DELETE,
            PipelinePermission.EXECUTE,
            PipelinePermission.VIEW_COSTS,
        }
    ),
    PipelineRole.VIEWER: frozenset(
        {
            PipelinePermission.READ,
        }
    ),
}


def has_permission(role: str, permission: str) -> bool:
    """Check if a role has a specific permission.

    Args:
        role: The user's role (admin, editor, viewer).
        permission: The permission to check (e.g. 'pipeline:read').

    Returns:
        True if the role grants the permission, False otherwise.
    """
    try:
        pipeline_role = PipelineRole(role)
    except ValueError:
        return False

    allowed = ROLE_PERMISSIONS.get(pipeline_role, frozenset())
    return permission in allowed


def get_permissions_for_role(role: str) -> list[str]:
    """Return all permissions granted to a role.

    Args:
        role: The user's role string.

    Returns:
        Sorted list of permission strings. Empty list for unknown roles.
    """
    try:
        pipeline_role = PipelineRole(role)
    except ValueError:
        return []

    return sorted(ROLE_PERMISSIONS.get(pipeline_role, frozenset()))
