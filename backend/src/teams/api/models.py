"""Pydantic request models for the Teams Service API."""

from pydantic import Field

from shared_utilities.models import BaseRequest


class CreateTeamRequest(BaseRequest):
    """Request body for creating a new team."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    department: str = Field(default="", max_length=255)
    visibility: str = Field(default="public", pattern="^(public|private)$")
    assigned_permission_sets: list[str] = Field(default_factory=list)


class UpdateTeamRequest(BaseRequest):
    """Request body for updating a team."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    department: str | None = Field(default=None, max_length=255)
    visibility: str | None = Field(default=None, pattern="^(public|private)$")
    assigned_permission_sets: list[str] | None = Field(default=None)


class UpdatePermissionSetsBody(BaseRequest):
    """Request body for updating team permission sets."""

    permission_set_ids: list[str] = Field(default_factory=list)


class AddTeamMemberRequest(BaseRequest):
    """Request body for adding a member to a team."""

    user_id: str = Field(..., min_length=1)
    email: str = Field(default="")
    given_name: str = Field(default="")
    family_name: str = Field(default="")


class GrantTeamAdminRequest(BaseRequest):
    """Grant per-team admin authority to a user."""

    user_id: str = Field(..., min_length=1, max_length=128)


class KeepExistingTeamsRequest(BaseRequest):
    """Body for POST /teams/keep-existing.

    The agents service sends the team ids it wants kept to the declared tenant;
    the teams Lambda keeps only those with a team row, returning each kept team's
    id and name. ``tenantId`` is read by the service-principal guard from
    the request to build the context (the declared tenant parameter); it
    is also declared here so the strict (``extra="forbid"``) parse accepts it.
    Route code never scopes on ``body.tenant_id`` — it uses ``get_current_context()``.
    """

    tenant_id: str = Field(..., min_length=1)
    team_ids: list[str] = Field(default_factory=list, max_length=200)
