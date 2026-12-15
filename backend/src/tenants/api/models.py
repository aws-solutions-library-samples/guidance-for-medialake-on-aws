"""Pydantic models for Tenants Service API.

Extracted from Configuration Service — defines request and response models
for tenant CRUD, member management, and tenant lifecycle operations.
"""

import re

from pydantic import BaseModel, Field, field_validator

from shared_utilities.models import BaseRequest, BaseResponse

# =============================================================================
# Tenant Value Objects
# =============================================================================


class TenantLimits(BaseModel):
    """Configurable limits for a tenant."""

    maxUsers: int = Field(default=100, ge=1, le=10000)
    maxStorageGb: int = Field(default=100, ge=1, le=100000)
    maxAssets: int = Field(default=10000, ge=1, le=10000000)
    maxCollections: int = Field(default=1000, ge=1, le=100000)


class TenantFeatureFlags(BaseModel):
    """Feature flags for a tenant.

    Only real, platform-level tenant capabilities belong here. ``aiTagging`` and
    ``videoTranscription`` were removed — those are *workflows*, not tenant
    features. The toggleable tenant features are ``apiKeys`` and
    ``workflowCanvas``; ``semanticSearch`` is a real search capability and
    ``onboardingEnabled`` is a system setup flag.
    ``collectionsTenantWideGrantsEnabled`` is the tenant setting
    ``collections.tenant_wide_grants_enabled`` (default on): whether collections may be
    shared with the whole tenant.
    """

    semanticSearch: bool = True
    workflowCanvas: bool = True
    apiKeys: bool = True
    onboardingEnabled: bool = True
    collectionsTenantWideGrantsEnabled: bool = True
    collectionsMaxPerTenant: int = 100_000


class TenantBranding(BaseModel):
    """Branding configuration for a tenant."""

    logoUrl: str | None = None
    primaryColor: str | None = None
    appName: str | None = None

    @field_validator("primaryColor")
    @classmethod
    def validate_color(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^#[0-9A-Fa-f]{6}$", v):
            raise ValueError("Invalid hex color format. Expected #RRGGBB")
        return v


# =============================================================================
# Tenant Response Models
# =============================================================================


class TenantResponse(BaseResponse):
    """Full response model for a tenant."""

    tenant_id: str
    name: str
    is_default: bool = False
    status: str = "active"
    limits: TenantLimits = Field(default_factory=TenantLimits)
    feature_flags: TenantFeatureFlags = Field(default_factory=TenantFeatureFlags)
    branding: TenantBranding = Field(default_factory=TenantBranding)
    created_at: str | None = None
    updated_at: str | None = None
    created_by: str | None = None

    @classmethod
    def from_domain(cls, tenant) -> "TenantResponse":
        """Convert a Tenant domain model to a full response.

        Maps domain TenantLimits/TenantFeatures/TenantBranding dataclasses
        to their Pydantic equivalents.
        """
        limits = (
            TenantLimits(
                maxUsers=tenant.limits.max_users,
                maxStorageGb=tenant.limits.max_storage_gb,
                maxAssets=tenant.limits.max_assets,
                maxCollections=tenant.limits.max_collections,
            )
            if tenant.limits
            else TenantLimits()
        )

        features = (
            TenantFeatureFlags(
                semanticSearch=tenant.features.semantic_search,
                workflowCanvas=tenant.features.workflow_canvas,
                apiKeys=tenant.features.api_keys,
                onboardingEnabled=tenant.features.onboarding_enabled,
                collectionsTenantWideGrantsEnabled=(
                    tenant.features.collections_tenant_wide_grants_enabled
                ),
                collectionsMaxPerTenant=tenant.features.collections_max_per_tenant,
            )
            if tenant.features
            else TenantFeatureFlags()
        )

        branding = (
            TenantBranding(
                logoUrl=tenant.branding.logo_url,
                primaryColor=tenant.branding.primary_color,
                appName=tenant.branding.app_name,
            )
            if tenant.branding
            else TenantBranding()
        )

        return cls(
            tenant_id=tenant.tenant_id,
            name=tenant.name,
            is_default=tenant.is_default,
            status=str(tenant.status),
            limits=limits,
            feature_flags=features,
            branding=branding,
            created_at=tenant.created_at,
            updated_at=tenant.updated_at,
            created_by=tenant.created_by,
        )


class TenantSummary(BaseResponse):
    """Compact response for tenant list endpoints."""

    tenant_id: str
    name: str
    status: str = "active"
    is_default: bool = False
    created_at: str | None = None

    @classmethod
    def from_domain(cls, tenant) -> "TenantSummary":
        """Convert a Tenant domain model to a summary response."""
        return cls(
            tenant_id=tenant.tenant_id,
            name=tenant.name,
            status=str(tenant.status),
            is_default=tenant.is_default,
            created_at=tenant.created_at,
        )


class TenantMemberResponse(BaseResponse):
    """Response model for a tenant member."""

    user_id: str
    tenant_id: str
    role: str
    status: str = "active"
    joined_at: str | None = None
    invited_by: str | None = None

    @classmethod
    def from_domain(cls, member) -> "TenantMemberResponse":
        """Convert a TenantMember domain model to a response."""
        return cls(
            user_id=member.user_id,
            tenant_id=member.tenant_id,
            role=str(member.role),
            status=str(member.status),
            joined_at=member.joined_at,
            invited_by=member.invited_by,
        )


# Keep MemberResponse as alias for backward compatibility
MemberResponse = TenantMemberResponse


# =============================================================================
# Tenant Request Models
# =============================================================================

VALID_MEMBER_ROLES = {"admin", "editor", "viewer"}


class FirstAdminRequest(BaseRequest):
    """First tenant admin identity supplied at tenant creation.

    A new tenant must never come up without an administrator, so the creating
    platform admin designates the first tenant admin inline. This identity is
    threaded onto ``TenantCreated`` and consumed by the provisioning worker,
    which creates the Cognito user (invite email), binds membership + active
    tenant, and grants the tenant's Admin set.
    """

    email: str = Field(..., min_length=3, max_length=254)
    givenName: str | None = Field(default=None, max_length=100)
    familyName: str | None = Field(default=None, max_length=100)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", v):
            raise ValueError("Invalid email address")
        return v


class CreateTenantRequest(BaseRequest):
    """Request model for creating a tenant.

    The tenant id is NOT supplied by the caller — it is auto-generated as a short
    prefixed UID (``tnt_<hex>``) by the create route. ``firstAdmin`` is REQUIRED:
    a tenant is provisioned with a first admin at creation so it is
    never left permissionless. A create without a first admin is rejected (422).
    """

    name: str = Field(..., min_length=2, max_length=100)
    firstAdmin: FirstAdminRequest
    limits: TenantLimits = Field(default_factory=TenantLimits)
    featureFlags: TenantFeatureFlags = Field(default_factory=TenantFeatureFlags)
    branding: TenantBranding = Field(default_factory=TenantBranding)


class UpdateTenantRequest(BaseRequest):
    """Request model for updating a tenant's name/config."""

    name: str = Field(..., min_length=2, max_length=100)


class UpdateTenantLimitsRequest(BaseRequest):
    """Request model for updating tenant limits. Partial update."""

    maxUsers: int | None = Field(default=None, ge=1, le=10000)
    maxStorageGb: int | None = Field(default=None, ge=1, le=100000)
    maxAssets: int | None = Field(default=None, ge=1, le=10000000)
    maxCollections: int | None = Field(default=None, ge=1, le=100000)


class UpdateTenantFeaturesRequest(BaseRequest):
    """Request model for updating tenant feature flags. Partial update.

    Only real, platform-level tenant capabilities are accepted. ``aiTagging`` and
    ``videoTranscription`` were removed — they are *workflows*, not tenant
    features, and the domain ``TenantFeatures`` model carries no such fields, so
    they were silently dropped on write.
    """

    semanticSearch: bool | None = None
    workflowCanvas: bool | None = None
    apiKeys: bool | None = None
    onboardingEnabled: bool | None = None
    collectionsTenantWideGrantsEnabled: bool | None = None
    collectionsMaxPerTenant: int | None = Field(default=None, ge=1, le=10_000_000)


class UpdateTenantBrandingRequest(BaseRequest):
    """Request model for updating tenant branding. Partial update."""

    logoUrl: str | None = None
    primaryColor: str | None = None
    appName: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("primaryColor")
    @classmethod
    def validate_color(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^#[0-9A-Fa-f]{6}$", v):
            raise ValueError("Invalid hex color format. Expected #RRGGBB")
        return v


class DeleteTenantRequest(BaseRequest):
    """Request model for deleting a tenant — TRIPLE confirmation.

    The API requires an explicit triple confirmation before an irreversible cascade
    delete proceeds (on top of the inactive-first + platform-authority guards):
      * ``confirm`` — the intent flag;
      * ``confirmTenantId`` — must exactly match the path tenant id (guards against
        deleting the wrong tenant);
      * ``confirmErasure`` — acknowledges the delete permanently erases all data.
    """

    confirm: bool = Field(..., description="Must be true to confirm deletion")
    confirmTenantId: str = Field(
        ..., min_length=1, description="Must exactly match the tenant id being deleted"
    )
    confirmErasure: bool = Field(
        ..., description="Must be true to acknowledge permanent, irreversible erasure"
    )


class AddMemberRequest(BaseRequest):
    """Request model for adding a member to a tenant."""

    userId: str = Field(..., min_length=1, max_length=128)
    # "none": access only through teams and direct grants.
    role: str = Field(default="viewer", pattern=r"^(none|admin|editor|viewer)$")


class CreateInvitationRequest(BaseRequest):
    """Invite a person by email to join a tenant."""

    email: str = Field(..., min_length=3, max_length=254)
    role: str = Field(default="viewer", pattern=r"^(none|admin|editor|viewer)$")

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", v):
            raise ValueError("Invalid email address")
        return v.strip().lower()


class InvitationResponse(BaseResponse):
    """An invitation row."""

    tenantId: str
    email: str
    role: str = "viewer"
    status: str = "pending"
    invitedBy: str | None = None
    createdAt: str | None = None
    expiresAt: str | None = None
    acceptedAt: str | None = None

    @classmethod
    def from_item(cls, item: dict) -> "InvitationResponse":
        return cls(
            tenantId=item.get("tenant_id", ""),
            email=item.get("email", ""),
            role=item.get("role", "viewer"),
            status=item.get("status", "pending"),
            invitedBy=item.get("invited_by"),
            createdAt=item.get("created_at"),
            expiresAt=item.get("expires_at"),
            acceptedAt=item.get("accepted_at"),
        )


class AcceptInvitationRequest(BaseRequest):
    """Accept an invitation via its token."""

    token: str = Field(..., min_length=8, max_length=128)


class UpdateMemberRoleRequest(BaseRequest):
    """Request model for updating a member's role."""

    role: str = Field(..., pattern=r"^(none|admin|editor|viewer)$")


class SetDelegationRequest(BaseRequest):
    """Request model for setting a capability's delegation posture.

    ``forcedValue`` is required only when ``posture == "forced"`` (feature
    toggles); the domain validator (``validate_control``) enforces that plus the
    never-delegatable / forceable rules.
    """

    posture: str = Field(..., pattern=r"^(delegated|reserved|forced)$")
    forcedValue: bool | None = Field(default=None)
