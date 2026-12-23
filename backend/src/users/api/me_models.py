"""Models for the signed-in user's own identity routes (served by the Users Lambda).

The ``/me`` URL space is the person's self-service API, but it spans two domains:
the Users domain owns identity, account and membership (these models), and the Me
domain owns preferences (``backend/src/me/api/models.py``).
"""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

from shared_utilities.models import BaseRequest, BaseResponse

#: Display name length after trimming, in characters.
DISPLAY_NAME_MIN = 1
DISPLAY_NAME_MAX = 64
#: Punctuation people's names use, besides letters, combining marks and digits.
DISPLAY_NAME_PUNCTUATION = frozenset(" .'-\u2019")


def normalize_display_name(value: str) -> str:
    """The display name as stored: NFC, trimmed, inner whitespace runs collapsed.

    Raises ValueError for an empty name, one over ``DISPLAY_NAME_MAX`` characters,
    or one with a character that is not a letter, combining mark, digit, space or
    one of ``. ' - ’``. Control and format characters are therefore refused, so a
    name cannot carry invisible text or reorder what other users see.
    """
    name = " ".join(unicodedata.normalize("NFC", value).split())
    if len(name) < DISPLAY_NAME_MIN:
        raise ValueError("Display name cannot be empty")
    if len(name) > DISPLAY_NAME_MAX:
        raise ValueError(f"Display name must be at most {DISPLAY_NAME_MAX} characters")
    for char in name:
        if char in DISPLAY_NAME_PUNCTUATION:
            continue
        if unicodedata.category(char)[0] not in ("L", "M", "N"):
            raise ValueError("Display name may contain letters, digits, spaces and . ' - only")
    return name


# =============================================================================
# Profile
# =============================================================================


class GroupInfo(BaseModel):
    """A team the user belongs to in the active tenant."""

    id: str
    name: str


class TenantInfo(BaseModel):
    id: str
    name: str
    isDefault: bool = False


class ProfileResponse(BaseResponse):
    userId: str
    email: str
    displayName: str = ""
    avatarUrl: str | None = None
    memberSince: datetime | None = None
    lastLogin: datetime | None = None
    mfaEnabled: bool = False
    tenant: TenantInfo | None = None
    groups: list[GroupInfo] = Field(default_factory=list)
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class UpdateProfileRequest(BaseRequest):
    """Only the display name can be changed here."""

    displayName: str = Field(..., max_length=256)

    @field_validator("displayName")
    @classmethod
    def validate_display_name(cls, value: str) -> str:
        return normalize_display_name(value)


# =============================================================================
# Account
# =============================================================================


class AccountResponse(BaseResponse):
    status: Literal["active", "disabled", "pending_deletion"] = "active"
    mfaEnabled: bool = False
    mfaType: str | None = None
    lastLogin: datetime | None = None
    createdAt: datetime | None = None
    deletionRequest: dict[str, Any] | None = None


class ChangePasswordRequest(BaseRequest):
    """Both fields are ``SecretStr``: ``str()``, ``repr()`` and JSON dumps render
    ``**********``, so logging the request cannot write a password. Read the values
    with ``.get_secret_value()`` only where they are handed to Cognito.
    """

    currentPassword: SecretStr = Field(..., min_length=1)
    newPassword: SecretStr = Field(..., min_length=14)

    @model_validator(mode="after")
    def passwords_different(self) -> ChangePasswordRequest:
        if self.currentPassword.get_secret_value() == self.newPassword.get_secret_value():
            raise ValueError("New password must be different from current password")
        return self


class ChangePasswordResponse(BaseResponse):
    message: str


# =============================================================================
# Tenant membership
# =============================================================================


class TenantBrandingInfo(BaseResponse):
    logoUrl: str | None = None
    primaryColor: str | None = None
    appName: str | None = None


class TenantMembershipResponse(BaseResponse):
    tenantId: str
    name: str
    role: str = "viewer"
    isActive: bool = False
    #: False when the tenant is suspended or inactive: it cannot be switched to.
    available: bool = True
    joinedAt: str | None = None
    branding: TenantBrandingInfo | None = None


class SetActiveTenantRequest(BaseRequest):
    tenantId: str = Field(..., min_length=1, max_length=50)


class AssistantContextResponse(BaseResponse):
    """Who an assistant is acting as (GET /me/assistant-context, the ``get_context`` tool).

    Deliberately small and free of account metadata: a model reads it on every session.
    ``id`` is the stable opaque user id (Cognito ``sub``) OpenAI's profile contract needs.
    """

    id: str
    name: str | None = None
    tenantId: str
    tenantName: str | None = None
    teams: list[str] = Field(default_factory=list)
    can: dict[str, list[str]] = Field(default_factory=dict)


class ActiveTenantResponse(BaseResponse):
    tenantId: str
    name: str
    role: str = "viewer"
    branding: TenantBrandingInfo | None = None
