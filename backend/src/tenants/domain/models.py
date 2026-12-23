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


class TenantSettings(InternalModel):
    """The lasting settings of a tenant, stored in the ``settings`` map of its config row.

    ``semantic_search``, ``workflow_canvas`` and ``onboarding_enabled`` were removed:
    nothing read them. A stored row may still hold them; they are ignored. A row that still
    holds the old ``feature_flags`` map is read as having no settings (every value at its
    default): there is no fallback read and no migration.
    """

    # Setting ``api_keys_enabled``. When False, API keys of the tenant stop working and no new
    # key can be created or rotated. The custom authorizer reads it straight from this map
    # (``shared_utilities.tenant_settings``), so the key is a contract.
    api_keys_enabled: bool = True
    # Setting ``collections.tenant_wide_grants_enabled``. When False, a collection cannot be
    # shared with the whole tenant and existing tenant-wide grants stop counting. Auth's
    # authorizer, the WebSocket subscribe check and the Collections service read it straight
    # from this map (``shared_utilities.tenant_settings``), so the key is a contract.
    collections_tenant_wide_grants_enabled: bool = True
    # Setting ``collections.max_per_tenant``: the soft quota on collections in the tenant.
    # Collections reads it through ``GET /tenants/{id}/settings`` and refuses a create past it.
    collections_max_per_tenant: int = 100_000
    # Setting ``pipelines.max_items_per_state_change``: the most assets one pipeline step may
    # archive, trash or restore. The node layer reads it through ``GET /tenants/{id}/settings``.
    pipeline_max_items_per_state_change: int = 100
    # Setting ``pipelines.max_notification_recipients``: the most people one send-notification
    # step may reach, after teams are expanded. Sent to the route as ``maxRecipients``.
    pipeline_max_notification_recipients: int = 50
    # Setting ``pipelines.share_links_enabled``: the switch for the set-share-link node. Off
    # until a tenant admin turns it on.
    pipeline_share_links_enabled: bool = False
    # Setting ``pipelines.max_share_link_hours``: the longest expiry set-share-link may ask for.
    pipeline_max_share_link_hours: int = 168
    # Setting ``pipelines.max_generations_per_run``: audio and video generations together,
    # per pipeline run. The Models Service holds the count.
    pipeline_max_generations_per_run: int = 5
    # Setting ``pipelines.max_vision_items_per_step``: the most images one detect-objects
    # step may send.
    pipeline_max_vision_items_per_step: int = 100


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
    settings: TenantSettings = Field(default_factory=TenantSettings)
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
