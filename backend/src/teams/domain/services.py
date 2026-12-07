"""Teams Service business logic — pure orchestration layer.

Team rows live in the Teams table only; Teams is the only writer of team
membership. (Teams used to mirror every team and member into a Cognito group;
groups are pool-wide names and are no longer used.)
Uses Powertools Logger and shared_utilities.new_prefixed_id() per AGENTS.md.
"""

from typing import Any

from aws_lambda_powertools import Logger

try:
    from domain.events import (  # type: ignore[import-not-found]
        TeamCreated,
        TeamDeleted,
        TeamMemberAdded,
        TeamMemberRemoved,
        TeamPermissionsUpdated,
        TeamRestored,
        TeamUpdated,
    )
    from domain.models import (  # type: ignore[import-not-found]
        TeamMember,
        TeamMetadata,
    )
    from domain.validation import (  # type: ignore[import-not-found]
        validate_create_request_fields,
        validate_permission_sets,
        validate_team_name,
    )

    from models import (  # type: ignore[import-not-found]
        CreateTeamRequest,
        UpdateTeamRequest,
    )
except (ModuleNotFoundError, ImportError):
    from domain.events import (
        TeamCreated,
        TeamDeleted,
        TeamMemberAdded,
        TeamMemberRemoved,
        TeamPermissionsUpdated,
        TeamRestored,
        TeamUpdated,
    )
    from domain.models import (
        TeamMember,
        TeamMetadata,
    )
    from domain.validation import (
        validate_create_request_fields,
        validate_permission_sets,
        validate_team_name,
    )

    from models import (
        CreateTeamRequest,
        UpdateTeamRequest,
    )
from shared_utilities import new_prefixed_id
from shared_utilities.events import publish_event
from shared_utilities.exceptions import (
    NotFoundError,
    ValidationError,
)
from shared_utilities.tenant_admins import Change

logger = Logger(child=True)


class TeamsService:
    """Orchestrates team operations (Teams table only)."""

    def __init__(self, repository: Any, members: Any = None, admins: Any = None) -> None:
        """``members`` answers ``is_member(user_id, tenant_id) -> bool`` from the
        tenant membership store. When given, only members of the tenant can be
        added to its teams.

        ``admins`` is the shared tenant-admin directory
        (``shared_utilities.tenant_admins.TenantAdmins``). When given, removing
        someone from a team or deleting a team is refused if it would leave
        the tenant without an active admin."""
        self.repository = repository
        self.members = members
        self.admins = admins

    def create_team(self, request: CreateTeamRequest, user_id: str) -> TeamMetadata:
        """Create a team; the creator becomes its first member."""
        validate_create_request_fields(request.name, request.assigned_permission_sets)
        # Auto-generated short prefixed UID (``team_<hex>``); callers never supply
        # an id.
        team_id = new_prefixed_id("team")

        team = TeamMetadata(
            tenant_id=self.repository.tenant_id,
            team_id=team_id,
            name=request.name,
            description=request.description,
            department=request.department,
            visibility=request.visibility,
            assigned_permission_sets=request.assigned_permission_sets,
        )

        created_team = self.repository.create_team(team, user_id)

        creator_membership_failed = False
        try:
            self.add_member(team_id, user_id, added_by=user_id)
        except Exception as e:
            # The creator's auto-membership failed. We do NOT roll back the team
            # (it exists and is usable), but this is surfaced to the caller so the
            # UI can warn the admin — a silent swallow could leave the creator
            # without the permissions team membership confers.
            creator_membership_failed = True
            logger.warning("Failed to auto-add creator as member", extra={"error": str(e)})

        # Re-read so the response reflects the authoritative member_count (the
        # add_member above bumps the persisted counter; the in-memory create
        # result still had the pre-increment value → create-vs-read drift).
        refreshed = self.repository.get_team(team_id)
        if refreshed is not None:
            created_team = refreshed

        # Transient, response-only marker (not persisted, excluded from storage
        # dumps) that the route promotes into the API envelope.
        created_team.creator_membership_failed = creator_membership_failed

        self._publish_event(
            TeamCreated(
                team_id=created_team.team_id,
                tenant_id=self.repository.tenant_id,
                name=created_team.name,
                created_by=user_id,
            )
        )
        return created_team

    def get_team(self, team_id: str) -> TeamMetadata:
        """Get team by ID or raise NotFoundError."""
        team = self.repository.get_team(team_id)
        if not team:
            raise NotFoundError(f"Team '{team_id}' not found")
        return team

    def update_team(self, team_id: str, request: UpdateTeamRequest, user_id: str) -> TeamMetadata:
        """Update team metadata."""
        existing = self.get_team(team_id)

        updates: dict[str, Any] = {}
        if request.name is not None:
            validate_team_name(request.name)
            updates["name"] = request.name
        if request.description is not None:
            updates["description"] = request.description
        if request.department is not None:
            updates["department"] = request.department
        if request.visibility is not None:
            updates["visibility"] = request.visibility
        if request.assigned_permission_sets is not None:
            validate_permission_sets(request.assigned_permission_sets)
            updates["assigned_permission_sets"] = request.assigned_permission_sets

        if not updates:
            return existing

        updated_team = self.repository.update_team(team_id, updates, user_id)
        self._publish_event(
            TeamUpdated(
                team_id=updated_team.team_id,
                tenant_id=self.repository.tenant_id,
                updated_fields=list(updates.keys()),
                updated_by=user_id,
            )
        )
        return updated_team

    def delete_team(self, team_id: str, user_id: str) -> TeamMetadata:
        """Soft-delete a team."""
        existing = self.get_team(team_id)
        if existing.status == "deleted":
            return existing
        self._guard_last_admin(Change(team=team_id))

        deleted_team = self.repository.soft_delete_team(team_id, user_id)
        self._publish_event(
            TeamDeleted(
                team_id=deleted_team.team_id,
                tenant_id=self.repository.tenant_id,
                deleted_by=user_id,
            )
        )
        return deleted_team

    def restore_team(self, team_id: str, user_id: str) -> TeamMetadata:
        """Restore a soft-deleted team."""
        existing = self.get_team(team_id)
        if existing.status != "deleted":
            raise ValidationError(f"Team '{team_id}' is not deleted", field="status")

        restored_team = self.repository.restore_team(team_id, user_id)
        self._publish_event(
            TeamRestored(
                team_id=restored_team.team_id,
                tenant_id=self.repository.tenant_id,
                restored_by=user_id,
            )
        )
        return restored_team

    def list_teams(
        self,
        limit: int = 50,
        next_token: str | None = None,
        include_deleted: bool = False,
        visibility: str | None = None,
    ) -> dict[str, Any]:
        """List teams with pagination."""
        teams, new_next_token = self.repository.list_teams(
            limit=limit,
            next_token=next_token,
            include_deleted=include_deleted,
            visibility=visibility,
        )
        return {
            "items": [t.to_api_response() for t in teams],
            "pagination": {
                "limit": limit,
                "nextToken": new_next_token,
                "hasMore": new_next_token is not None,
            },
        }

    def list_member_teams(self, user_id: str) -> list[dict[str, Any]]:
        """The user's active teams in this tenant, in the team-list item shape."""
        teams = []
        for team_id in self.repository.list_user_team_ids(user_id):
            team = self.repository.get_team(team_id)
            if team is not None and team.status != "deleted":
                teams.append(team.to_api_response())
        return teams

    def add_member(
        self,
        team_id: str,
        user_id: str,
        added_by: str,
        *,
        email: str = "",
        given_name: str = "",
        family_name: str = "",
    ) -> TeamMember:
        """Add a member of the tenant to an active team."""
        team = self.get_team(team_id)
        if team.status == "deleted":
            # A deleted team grants nothing; adding to it would be a silent no-op.
            raise NotFoundError(f"Team '{team_id}' not found")
        tenant_id = self.repository.tenant_id
        if self.members is not None and not self.members.is_member(user_id, tenant_id):
            raise ValidationError(
                "Only members of this tenant can be added to its teams",
                field="userId",
            )
        member = self.repository.add_member(
            team_id,
            user_id,
            added_by,
            email=email,
            given_name=given_name,
            family_name=family_name,
        )

        self._publish_event(
            TeamMemberAdded(
                team_id=team_id,
                tenant_id=self.repository.tenant_id,
                user_id=user_id,
                added_by=added_by,
            )
        )
        return member

    def remove_member(self, team_id: str, user_id: str, removed_by: str) -> None:
        """Remove a member from a team (refused if it removes the last admin)."""
        self._guard_last_admin(Change(team_member=(team_id, user_id)))
        self.repository.remove_member(team_id, user_id)

        self._publish_event(
            TeamMemberRemoved(
                team_id=team_id,
                tenant_id=self.repository.tenant_id,
                user_id=user_id,
                removed_by=removed_by,
            )
        )

    def list_members(
        self, team_id: str, limit: int = 50, next_token: str | None = None
    ) -> dict[str, Any]:
        """List team members with pagination."""
        self.get_team(team_id)

        members, new_next_token = self.repository.list_members(
            team_id=team_id, limit=limit, next_token=next_token
        )
        return {
            "items": [m.to_api_response() for m in members],
            "pagination": {
                "limit": limit,
                "nextToken": new_next_token,
                "hasMore": new_next_token is not None,
            },
        }

    def update_permission_sets(
        self, team_id: str, permission_set_ids: list[str], user_id: str
    ) -> TeamMetadata:
        """Update team permission set assignments."""
        validate_permission_sets(permission_set_ids)
        self.get_team(team_id)
        updated_team = self.repository.update_team(
            team_id, {"assigned_permission_sets": permission_set_ids}, user_id
        )
        self._publish_event(
            TeamPermissionsUpdated(
                team_id=team_id,
                tenant_id=self.repository.tenant_id,
                permission_set_ids=permission_set_ids,
                updated_by=user_id,
            )
        )
        return updated_team

    # ------------------------------------------------------------------
    # Per-team administration (ABAC grant)
    # ------------------------------------------------------------------

    def grant_team_admin(self, team_id: str, user_id: str, granted_by: str) -> None:
        """Delegate per-team administration to a user (ABAC grant, no role enum)."""
        self.get_team(team_id)  # 404 if the team doesn't exist
        self.repository.add_team_admin(team_id, user_id, granted_by)

    def revoke_team_admin(self, team_id: str, user_id: str) -> None:
        """Revoke a per-team admin grant."""
        self.get_team(team_id)
        self.repository.remove_team_admin(team_id, user_id)

    def list_team_admins(self, team_id: str) -> list[str]:
        self.get_team(team_id)
        return self.repository.list_team_admins(team_id)

    def is_team_admin(self, team_id: str, user_id: str) -> bool:
        """Whether the user holds a per-team admin grant for THIS team (AC #2)."""
        return self.repository.is_team_admin(team_id, user_id)

    def _guard_last_admin(self, change: Change) -> None:
        if self.admins is not None:
            self.admins.guard(self.repository.tenant_id, change)

    def _publish_event(self, event: Any) -> None:
        """Publish domain event, logging failures as warnings."""
        try:
            publish_event(event)
        except Exception as e:
            logger.warning("Failed to publish event", extra={"error": str(e)})
