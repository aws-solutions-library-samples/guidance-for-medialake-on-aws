"""Pydantic models for the Users Service admin API.

Request and response models for the tenant- and platform-scoped user
administration routes. Profile, settings and favorites belong to the Me
service (``backend/src/me/api/models.py``).

All models use Pydantic v2 for validation and serialization.
"""

import re
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints, field_validator, model_validator

from shared_utilities.membership_types import MemberRole
from shared_utilities.models import BaseRequest

#: A user id as the API accepts it: the Cognito ``sub``. Deliberately excludes
#: ``@`` and ``.``: the pool signs in by email, so Cognito would accept an email
#: in place of a sub, and the users routes must not act on (or answer about) an
#: identity addressed by email. Cognito subs are not guaranteed to be RFC UUIDs,
#: so the pattern is a character class rather than a UUID shape.
UserId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    ),
]


# =============================================================================
# Admin User Management Models (V1.0)
# =============================================================================


class _CamelCaseRequest(BaseRequest):
    """A request body that takes the documented camelCase names only.

    ``BaseRequest`` also accepts the Python field names (``populate_by_name``), so
    this API took ``given_name`` as well as ``givenName`` while the tenants API took
    only ``givenName``. One spelling per field, the one every response and the
    frontend already use: a snake_case key is now an unknown field (400).
    """

    # Pydantic 2.11+ turns ``populate_by_name`` into ``validate_by_name``, so the
    # by-name switch is the one to turn off; aliases stay the way in.
    model_config = ConfigDict(
        **{
            k: v
            for k, v in BaseRequest.model_config.items()
            if k not in ("populate_by_name", "validate_by_name", "validate_by_alias")
        },
        validate_by_name=False,
        validate_by_alias=True,
    )


class CreateUserRequest(_CamelCaseRequest):
    """Request model for creating a user.

    ``tenant_id`` is optional: when absent (or blank) the route defaults to the
    caller's token tenant (a tenant admin creates users in their own
    tenant). An explicit ``tenant_id`` naming a DIFFERENT tenant is a
    cross-tenant operation requiring platform authority; the route
    enforces that gate.
    """

    email: str = Field(..., min_length=5, max_length=254)
    tenant_id: str | None = Field(
        default=None,
        max_length=128,
        description="Target tenant ID (defaults to the caller's token tenant)",
    )
    given_name: str | None = Field(default=None, max_length=100)
    family_name: str | None = Field(default=None, max_length=100)
    #: Baseline access in the tenant. ``none`` means teams only; teams are added
    #: afterwards through the Teams API.
    role: MemberRole = MemberRole.VIEWER

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        if not re.match(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", v):
            raise ValueError("Invalid email format")
        return v.lower().strip()

    @field_validator("tenant_id")
    @classmethod
    def validate_tenant_id(cls, v: str | None) -> str | None:
        # Normalize a blank/whitespace tenant to "absent" so the route's
        # token-tenant defaulting applies (the UI sends '' when no tenant
        # was explicitly selected).
        if v is None:
            return None
        v = v.strip()
        return v or None


class UpdateUserRequest(_CamelCaseRequest):
    """Request model for updating user attributes."""

    given_name: str | None = Field(default=None, max_length=100)
    family_name: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def check_at_least_one(self) -> "UpdateUserRequest":
        if self.given_name is None and self.family_name is None:
            raise ValueError("At least one field must be provided")
        return self


class DeleteUserRequest(BaseRequest):
    """Request model for deleting a user."""

    confirm: bool = Field(..., description="Must be true to confirm deletion")


# =============================================================================
# Batch Operation Models (V1.1)
# =============================================================================


class BatchUserIdsRequest(BaseRequest):
    """Request model for batch enable/disable."""

    userIds: list[UserId] = Field(..., min_length=1, max_length=100)


class BatchDeleteRequest(BaseRequest):
    """Request model for batch delete."""

    userIds: list[UserId] = Field(..., min_length=1, max_length=100)
    confirm: bool = Field(..., description="Must be true to confirm deletion")
