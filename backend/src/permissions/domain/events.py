"""Permissions domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class PermissionSetCreated:
    """Published when a new permission set is created.

    ``metadata_grants_mutated`` is the audit detail flag: ``True``
    when this create carried a non-empty ``metadata_grants`` set, so Activity can
    identify a metadata-grants mutation without diffing the record.
    """

    tenant_id: str = ""
    permission_set_id: str = ""
    name: str = ""
    metadata_grants_mutated: bool = False
    source: str = field(default="media-lake.permissions", init=False)
    detail_type: str = field(default="PermissionSetCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "permission_set",
        "resource_id": "permission_set_id",
        "resource_label": "name",
    }


@dataclass
class PermissionSetUpdated:
    """Published when a permission set is updated.

    ``metadata_grants_mutated`` is the audit detail flag: ``True``
    when the update payload touched ``metadata_grants`` (the escalation-guarded
    mutation), so Activity can identify a metadata-grants mutation distinctly
    from an ordinary field update.
    """

    tenant_id: str = ""
    permission_set_id: str = ""
    name: str = ""
    metadata_grants_mutated: bool = False
    source: str = field(default="media-lake.permissions", init=False)
    detail_type: str = field(default="PermissionSetUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "permission_set",
        "resource_id": "permission_set_id",
        "resource_label": "name",
    }


@dataclass
class PermissionSetDeleted:
    """Published when a permission set is archived/deleted."""

    tenant_id: str = ""
    permission_set_id: str = ""
    name: str = ""
    source: str = field(default="media-lake.permissions", init=False)
    detail_type: str = field(default="PermissionSetDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "permission_set",
        "resource_id": "permission_set_id",
        "resource_label": "name",
    }


@dataclass
class TeamPermissionSetAssigned:
    """Published when a team is assigned a permission set."""

    tenant_id: str = ""
    team_name: str = ""
    permission_set_id: str = ""
    source: str = field(default="media-lake.permissions", init=False)
    detail_type: str = field(default="TeamPermissionSetAssigned", init=False)
    # Legacy propagation duplicate of PrincipalPermissionSetAssigned (emitted
    # alongside it for TEAM assignments); logging both would double-count the act.
    activity: ClassVar[None] = None


@dataclass
class TeamPermissionSetUnassigned:
    """Published when a team is unassigned from a permission set."""

    tenant_id: str = ""
    team_name: str = ""
    permission_set_id: str = ""
    source: str = field(default="media-lake.permissions", init=False)
    detail_type: str = field(default="TeamPermissionSetUnassigned", init=False)
    # Legacy propagation duplicate of PrincipalPermissionSetUnassigned (emitted
    # alongside it for TEAM unassignments); logging both would double-count the act.
    activity: ClassVar[None] = None


@dataclass
class PrincipalPermissionSetAssigned:
    """Published when a principal (user/team) is assigned a permission set.

    Subject-type-agnostic sibling of ``TeamPermissionSetAssigned``. Carries ``principal_type`` + ``principal_id`` so the resolution
    worker can recompute the right principal's ``RESOLVED_PERMISSIONS``. The
    team-specific events are still emitted for TEAM assignments (below) so
    existing EventBridge rules and the permission propagation contract are not
    broken; this event is emitted for every assignment (incl. USER).
    """

    tenant_id: str = ""
    principal_type: str = ""
    principal_id: str = ""
    permission_set_id: str = ""
    source: str = field(default="media-lake.permissions", init=False)
    detail_type: str = field(default="PrincipalPermissionSetAssigned", init=False)
    activity: ClassVar[dict] = {
        "action": "assigned",
        "resource_type": "permission_set",
        "resource_id": "permission_set_id",
    }


@dataclass
class PrincipalPermissionSetUnassigned:
    """Published when a principal (user/team) is unassigned from a permission set."""

    tenant_id: str = ""
    principal_type: str = ""
    principal_id: str = ""
    permission_set_id: str = ""
    source: str = field(default="media-lake.permissions", init=False)
    detail_type: str = field(default="PrincipalPermissionSetUnassigned", init=False)
    activity: ClassVar[dict] = {
        "action": "revoked",
        "resource_type": "permission_set",
        "resource_id": "permission_set_id",
    }
