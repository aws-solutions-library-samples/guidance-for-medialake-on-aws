"""Teams domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field


@dataclass
class TeamCreated:
    """Published when a new team is created."""

    team_id: str = ""
    tenant_id: str = ""
    name: str = ""
    created_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamCreated", init=False)


@dataclass
class TeamUpdated:
    """Published when team metadata changes."""

    team_id: str = ""
    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamUpdated", init=False)


@dataclass
class TeamDeleted:
    """Published when a team is soft-deleted."""

    team_id: str = ""
    tenant_id: str = ""
    deleted_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamDeleted", init=False)


@dataclass
class TeamRestored:
    """Published when a team is restored from deletion."""

    team_id: str = ""
    tenant_id: str = ""
    restored_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamRestored", init=False)


@dataclass
class TeamMemberAdded:
    """Published when a user is added to a team."""

    team_id: str = ""
    tenant_id: str = ""
    user_id: str = ""
    added_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamMemberAdded", init=False)


@dataclass
class TeamMemberRemoved:
    """Published when a user is removed from a team."""

    team_id: str = ""
    tenant_id: str = ""
    user_id: str = ""
    removed_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamMemberRemoved", init=False)


@dataclass
class TeamPermissionsUpdated:
    """Published when team permission sets are changed."""

    team_id: str = ""
    tenant_id: str = ""
    permission_set_ids: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TeamPermissionsUpdated", init=False)


@dataclass
class TenantDataErased:
    """Erasure-completion ack for the tenant-deletion cascade.

    Published by the teams deprovision worker after it erases a deleted tenant's
    teams, memberships, and per-team admin grants in response to
    ``TenantDeletionRequested``. ``domain`` + counts let the 8.5 verification
    confirm the teams subscriber completed against the contract version.
    """

    tenant_id: str = ""
    domain: str = "teams"
    teams_deleted: int = 0
    members_deleted: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.teams", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
