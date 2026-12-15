"""Tenant domain models — pure Python, no AWS imports.

Hydration uses ``Model.model_validate(item)`` directly. No ``from_dynamo_item()``
is needed because ``InternalModel.extra="ignore"`` drops the structural keys
(PK, SK, GSI*PK, GSI*SK) automatically.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from shared_utilities.membership_types import (  # noqa: F401 - re-exported domain vocabulary
    MemberRole,
    MembershipStatus,
)
from shared_utilities.models import InternalModel


class TenantStatus(StrEnum):
    """Valid lifecycle statuses for a tenant.

    ``provisioning`` is a created tenant whose per-tenant content indexes are not all
    reconciled yet; ``activate_tenant`` moves it to ``active`` once every step is done.
    """

    PROVISIONING = "provisioning"
    ACTIVE = "active"
    INACTIVE = "inactive"
    SUSPENDED = "suspended"
    DELETED = "deleted"


class TenantLimits(InternalModel):
    """Configurable resource limits for a tenant."""

    max_users: int = 100
    max_storage_gb: int = 100
    max_assets: int = 10000
    max_collections: int = 1000


class TenantFeatures(InternalModel):
    """Feature flags for a tenant."""

    semantic_search: bool = True
    workflow_canvas: bool = True
    api_keys: bool = True
    # When False, platform admins have disabled the onboarding experience
    # (welcome modal + guided tours) org-wide. Per-user completion/dismissal is
    # tracked separately in the me/settings 'onboarding' namespace.
    onboarding_enabled: bool = True
    # Setting ``collections.tenant_wide_grants_enabled``. When False, a collection cannot be
    # shared with the whole tenant and existing tenant-wide grants stop counting. Auth's
    # authorizer, the WebSocket subscribe check and the Collections service read it straight
    # from this map (``shared_utilities.tenant_settings``), so the key is a contract.
    collections_tenant_wide_grants_enabled: bool = True
    # Setting ``collections.max_per_tenant``: the soft quota on collections in the tenant.
    # Collections reads it through ``GET /tenants/{id}/settings`` and refuses a create past it.
    collections_max_per_tenant: int = 100_000


class TenantBranding(InternalModel):
    """Branding configuration for a tenant."""

    logo_url: str | None = None
    primary_color: str | None = None
    app_name: str | None = None


class Tenant(InternalModel):
    """Core tenant entity."""

    tenant_id: str
    name: str
    status: TenantStatus = TenantStatus.ACTIVE
    is_default: bool = False
    limits: TenantLimits = Field(default_factory=TenantLimits)
    # Accept both ``features`` and the storage key ``feature_flags`` for the
    # same attribute: the DynamoDB item stores ``feature_flags`` while the
    # domain/response code reads ``tenant.features``. Using validation_alias
    # keeps hydration consistent with the storage shape.
    features: TenantFeatures = Field(
        default_factory=TenantFeatures,
        validation_alias="feature_flags",
    )
    branding: TenantBranding = Field(default_factory=TenantBranding)
    created_at: str | None = None
    updated_at: str | None = None
    created_by: str | None = None
    #: The provisioning steps acknowledged so far (``assets-index``, ...).
    provisioning_done: set[str] = Field(default_factory=set)


class TenantMember(InternalModel):
    """A member belonging to a tenant."""

    user_id: str
    tenant_id: str
    role: MemberRole = MemberRole.VIEWER
    #: A row written before status existed is active.
    status: MembershipStatus = MembershipStatus.ACTIVE
    joined_at: str | None = None
    invited_by: str | None = None


class InvitationStatus(StrEnum):
    """Lifecycle of a tenant invitation."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    EXPIRED = "expired"
    REVOKED = "revoked"


class TenantInvitation(InternalModel):
    """An email invitation to join a tenant.

    Stored tenant-scoped with a 7-day DynamoDB TTL. ``status`` is stored, but a
    still-``pending`` invitation past ``expires_at`` is reported as ``expired``
    (derived) even before the TTL sweep removes the row. ``token`` backs the
    invite-accept link and is looked up by a dedicated token index.
    """

    tenant_id: str
    email: str
    role: MemberRole = MemberRole.VIEWER
    status: InvitationStatus = InvitationStatus.PENDING
    token: str = ""
    invited_by: str | None = None
    created_at: str | None = None
    expires_at: str | None = None
    accepted_at: str | None = None
