"""Teams domain models — pure Python, no AWS imports.

This module defines the data structures used by the Teams Service
for team entities, membership, and API requests/responses.

Models inherit from ``InternalModel`` (snake_case, no alias generator),
which is the canonical base class for storage/domain entities. See
``layers/shared-utilities/python/shared_utilities/models.py``.

Teams is a simple domain:
no ``from_dynamo_item()`` is required — the repository calls
``Model.model_validate(item)`` directly and ``InternalModel.extra="ignore"``
drops ``PK``/``SK``/``GSI*`` attributes automatically.
"""

from datetime import UTC, datetime
from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel


class TeamMetadata(InternalModel):
    """Team metadata entity stored in DynamoDB.

    Storage shape is pure snake_case. The API boundary (``json_response()``)
    converts keys to camelCase at the wire level — domain/infra code never
    sees camelCase.

    Attributes:
        tenant_id: Tenant that owns the team.
        team_id: Unique team identifier.
        name: Display name for the team.
        description: Optional team description.
        department: Optional department association.
        visibility: Team visibility ("public" or "private").
        assigned_permission_sets: List of permission set IDs.
        member_count: Number of members in the team.
        status: Team status (active, deleted).
        created_at: Creation timestamp.
        created_by: User who created the team.
        updated_at: Last update timestamp.
        updated_by: User who last updated the team.
        version: Optimistic locking version.
        deleted_at: Deletion timestamp (if soft-deleted).
        deleted_by: User who deleted the team.
        scheduled_purge_at: When the team will be permanently deleted.
    """

    tenant_id: str
    team_id: str
    name: str
    description: str = ""
    department: str = ""
    visibility: str = "public"
    assigned_permission_sets: list[str] = Field(default_factory=list)
    member_count: int = 0
    status: str = "active"
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""
    version: int = 1
    deleted_at: str | None = None
    deleted_by: str | None = None
    scheduled_purge_at: str | None = None
    # Transient, RESPONSE-ONLY marker: set by ``create_team`` to True
    # when the creator's auto-membership add failed, so the API/UI can warn that
    # the team was created but the creator may lack membership. Defaults to None
    # so ``exclude_none=True`` drops it from BOTH the DynamoDB write (in
    # ``repository.create_team``) and every non-create response — it only appears
    # on the create response when explicitly set.
    creator_membership_failed: bool | None = None

    def to_api_response(self) -> dict[str, Any]:
        """Serialize for an API response envelope.

        Returns a snake_case dict. ``json_response()`` converts the
        dict keys to camelCase at the HTTP boundary.
        ``exclude_none=True`` drops unset deletion metadata so the
        response shape matches the legacy ``to_dict`` contract.
        """
        return self.model_dump(mode="json", exclude_none=True)


class TeamMember(InternalModel):
    """Team member entity stored in DynamoDB."""

    tenant_id: str
    team_id: str
    user_id: str
    email: str = ""
    given_name: str = ""
    family_name: str = ""
    added_at: str = ""
    added_by: str = ""

    def to_api_response(self) -> dict[str, Any]:
        """Serialize for an API response envelope (snake_case dict)."""
        return self.model_dump(mode="json")


def get_current_timestamp() -> str:
    """Get current UTC timestamp in ISO format."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
