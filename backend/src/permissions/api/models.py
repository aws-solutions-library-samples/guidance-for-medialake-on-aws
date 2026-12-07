"""Pydantic request models for the Permissions Service API."""

from pydantic import Field

from shared_utilities.metadata_grants import (
    MAX_METADATA_GRANTS,
    MAX_NAMESPACES_PER_GRANT,
)
from shared_utilities.models import BaseRequest


class PipelineGrantRequest(BaseRequest):
    """One per-action pipeline grant.

    ``actions`` ⊆ the 8-action vocabulary (view|edit|deploy|test|trigger|
    promote|abort_redrive|delete) or ``["*"]``; targets are individual
    ``pipeline_ids`` (or ``"*"``) and/or normalized-lowercase ``tags``.
    """

    actions: list[str] = Field(..., min_length=1)
    pipeline_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class MetadataGrantRequest(BaseRequest):
    """One per-action metadata grant (Schema Service).

    ``actions`` ⊆ the 3-action vocabulary (write|promote|rollback); ``namespaces``
    are namespace names (or ``["*"]``); ``scopes`` is optional (omitted = all
    scopes) and ⊆ (asset|entity|relationship|collection). Deny-by-default and
    strictly tenant-bound — see ``shared_utilities.metadata_grants``.
    """

    actions: list[str] = Field(..., min_length=1)
    namespaces: list[str] = Field(
        ...,
        min_length=1,
        max_length=MAX_NAMESPACES_PER_GRANT,
    )
    scopes: list[str] | None = None


class CreatePermissionSetRequest(BaseRequest):
    """Request body for creating a new permission set."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    permissions: dict[str, bool] = Field(...)
    pipeline_grants: list[PipelineGrantRequest] = Field(default_factory=list)
    # Optional on create. When present, the actor must hold
    # ``permissions:manage_metadata_grants``; ``None`` distinguishes
    # "not supplied" from an explicit empty list on update.
    metadata_grants: list[MetadataGrantRequest] | None = Field(
        default=None,
        max_length=MAX_METADATA_GRANTS,
    )


class UpdatePermissionSetRequest(BaseRequest):
    """Request body for updating an existing permission set."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    permissions: dict[str, bool] | None = None
    pipeline_grants: list[PipelineGrantRequest] | None = None
    # ``None`` means "not touched" — the escalation guard fires (and the field is
    # written) ONLY when this is present in the payload.
    metadata_grants: list[MetadataGrantRequest] | None = Field(
        default=None,
        max_length=MAX_METADATA_GRANTS,
    )


class AssignTeamRequest(BaseRequest):
    """Request body for assigning a team to a permission set."""

    team_name: str = Field(..., min_length=1, max_length=255)


class AssignUserRequest(BaseRequest):
    """Request body for assigning a user to a permission set.

    ``user_id`` is the target principal's identifier (the Cognito ``sub``). The
    *assigner's* identity, tenant, and scopes always come from the request
    context — never from this body (``BaseRequest`` forbids extra fields, so a
    body-supplied tenant/assigner is structurally impossible).
    """

    user_id: str = Field(..., min_length=1, max_length=255)
