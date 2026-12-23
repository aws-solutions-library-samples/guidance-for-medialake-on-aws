"""Pydantic models for Configuration Service API.

Defines request and response models for tenant management and system settings.
"""

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from shared_utilities.models import BaseRequest, BaseResponse


# =============================================================================
# Tenant Defaults (config-service local)
# =============================================================================
#
# Tenant request and response models belong to the tenants service
# (backend/src/tenants/).
# ``TenantDefaults`` is retained because it is still used locally by
# ``SystemSettingsResponse`` (the tenant-defaults surface), which is
# config-service-owned and unrelated to tenant CRUD.


class TenantDefaults(BaseModel):
    """The tenant settings new tenants start with (config-service local)."""

    apiKeysEnabled: bool = True
    voiceLibrary: bool = False
    characterLibrary: bool = False
    styleLibrary: bool = False


# =============================================================================
# System Settings Models
# =============================================================================


class BucketConfig(BaseModel):
    """S3 bucket configuration."""

    thumbnails: str = ""
    processing: str = ""


class SystemSettingsResponse(BaseResponse):
    """Response model for system settings."""

    buckets: BucketConfig = Field(default_factory=BucketConfig)
    tenantDefaults: TenantDefaults = Field(default_factory=TenantDefaults)
    defaultTenantId: str = "default"

    @classmethod
    def from_domain(cls, settings) -> "SystemSettingsResponse":
        """Convert a SystemSettings domain model to a response."""
        buckets = (
            BucketConfig(
                thumbnails=settings.buckets.thumbnails,
                processing=settings.buckets.processing,
            )
            if settings.buckets
            else BucketConfig()
        )
        tenant_defaults = (
            TenantDefaults(
                apiKeysEnabled=settings.tenant_defaults.api_keys_enabled,
                voiceLibrary=settings.tenant_defaults.voice_library,
                characterLibrary=settings.tenant_defaults.character_library,
                styleLibrary=settings.tenant_defaults.style_library,
            )
            if settings.tenant_defaults
            else TenantDefaults()
        )
        return cls(
            buckets=buckets,
            tenantDefaults=tenant_defaults,
            defaultTenantId=settings.default_tenant_id,
        )


class UpdateTenantDefaults(BaseModel):
    """Partial tenant-default settings for system settings.

    Unknown members are refused, so a client that still sends a removed name
    (``apiKeys``, ``semanticSearch``, ``workflowCanvas``) gets a 400 instead of a silent no-op.
    """

    model_config = ConfigDict(extra="forbid")

    apiKeysEnabled: bool | None = None
    voiceLibrary: bool | None = None
    characterLibrary: bool | None = None
    styleLibrary: bool | None = None


class UpdateSystemSettingsRequest(BaseRequest):
    """Partial update for platform system settings ("tenant defaults").

    Only the tenant defaults new tenants inherit are editable here; buckets
    and ``defaultTenantId`` are deploy-time infrastructure, not runtime-editable.
    Each setting is optional so an admin can change one without resending the rest;
    the repository merges field-by-field.
    """

    tenantDefaults: UpdateTenantDefaults | None = None


# =============================================================================
# Release Flag Models
# =============================================================================


class UpdateReleaseFlagsRequest(BaseRequest):
    """PATCH /config/release-flags.

    ``flags`` maps a catalog key to ``true`` or ``false`` (store that value) or ``null``
    (reset to the catalog default). At least one key. Extra fields are refused, and a value
    must be a real boolean, so ``"true"`` and ``1`` are 400.
    """

    flags: dict[str, StrictBool | None] = Field(min_length=1)


# =============================================================================
# System Onboarding Models (platform-level system-setup walkthrough)
# =============================================================================


class TenantOnboardingPolicyResponse(BaseResponse):
    """GET/PUT /config/onboarding/tenant."""

    enabled: bool = True
    updatedBy: str | None = None
    updatedAt: str | None = None

    @classmethod
    def from_domain(cls, policy) -> "TenantOnboardingPolicyResponse":
        return cls(enabled=policy.enabled, updatedBy=policy.updated_by, updatedAt=policy.updated_at)


class UpdateTenantOnboardingPolicyRequest(BaseRequest):
    """PUT /config/onboarding/tenant body."""

    # Strict: this is a stored policy switch, and "yes"/"1" silently becoming True
    # is exactly the kind of coercion that makes a policy look saved when it is not
    # what the client meant.
    enabled: StrictBool


class LibraryFlags(BaseModel):
    """The reference-library flags, resolved for the tenant."""

    voiceLibrary: bool = False
    characterLibrary: bool = False
    styleLibrary: bool = False


class CostConfirmationResponse(BaseResponse):
    enabled: bool = True
    thresholdUsd: float = 1.0


class TenantPolicyResponse(BaseResponse):
    """GET/PUT /config/policy — the tenant's effective feature policy."""

    featureFlags: LibraryFlags = Field(default_factory=LibraryFlags)
    costConfirmation: CostConfirmationResponse = Field(default_factory=CostConfirmationResponse)
    updatedBy: str | None = None
    updatedAt: str | None = None

    @classmethod
    def from_domain(cls, policy) -> "TenantPolicyResponse":
        return cls(
            featureFlags=LibraryFlags(
                voiceLibrary=policy.voice_library,
                characterLibrary=policy.character_library,
                styleLibrary=policy.style_library,
            ),
            costConfirmation=CostConfirmationResponse(
                enabled=policy.cost_confirmation.enabled,
                thresholdUsd=policy.cost_confirmation.threshold_usd,
            ),
            updatedBy=policy.updated_by,
            updatedAt=policy.updated_at,
        )


class UpdateLibraryFlags(BaseModel):
    """Partial library-flag toggles; an absent flag is left as it is."""

    voiceLibrary: StrictBool | None = None
    characterLibrary: StrictBool | None = None
    styleLibrary: StrictBool | None = None


class UpdateCostConfirmation(BaseModel):
    enabled: StrictBool | None = None
    thresholdUsd: float | None = Field(default=None, ge=0, le=100_000)


class UpdateTenantPolicyRequest(BaseRequest):
    """PUT /config/policy body (partial; the repository merges field-by-field)."""

    featureFlags: UpdateLibraryFlags | None = None
    costConfirmation: UpdateCostConfirmation | None = None


class SystemOnboardingResponse(BaseResponse):
    """Response model for the platform system-setup onboarding state."""

    status: str = "pending"
    completedSteps: list[str] = Field(default_factory=list)
    version: int = 1
    enabled: bool = True
    completedBy: str | None = None
    completedAt: str | None = None
    updatedAt: str | None = None

    @classmethod
    def from_domain(cls, state) -> "SystemOnboardingResponse":
        """Convert a SystemOnboardingState domain model to a response."""
        return cls(
            status=state.status,
            completedSteps=state.completed_steps,
            version=state.version,
            enabled=state.enabled,
            completedBy=state.completed_by,
            completedAt=state.completed_at,
            updatedAt=state.updated_at,
        )


class UpdateSystemOnboardingRequest(BaseRequest):
    """Request model for updating the system-setup onboarding state (partial)."""

    status: str | None = Field(default=None, pattern=r"^(pending|completed|dismissed)$")
    completedSteps: list[str] | None = None
    version: int | None = Field(default=None, ge=1)
    enabled: bool | None = None


# =============================================================================
# Error Models
# =============================================================================


class ErrorDetail(BaseModel):
    """Error detail for API responses."""

    code: str
    message: str
    field: str | None = None


class ErrorResponse(BaseResponse):
    """Standard error response."""

    success: bool = False
    error: ErrorDetail


# =============================================================================
# Satellite Response Models
# =============================================================================


class SatelliteResponse(BaseResponse):
    """Response model for a satellite region/account."""

    satellite_id: str
    tenant_id: str
    region: str
    account_id: str
    display_name: str = ""
    description: str = ""
    type: str
    status: str = "pending"
    managed_by: str = "app"
    provisioning_role_arn: str | None = None
    execution_role_arn: str | None = None
    external_id: str | None = None
    deployed_stack_version: str | None = None
    event_bus_arn: str | None = None
    artifact_bucket: str | None = None
    pipeline_io_bucket: str | None = None
    layers: dict = Field(default_factory=dict)
    layer_sync_status: str = "current"
    artifact_sync_status: str = "current"
    proxy_regions: list = Field(default_factory=list)
    active_connectors: int = 0
    active_pipelines: int = 0
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_domain(cls, satellite) -> "SatelliteResponse":
        """Convert a SatelliteRecord domain model OR a repository dict to a response.

        Accepts either a ``SatelliteRecord`` Pydantic instance (legacy callers)
        or a snake_case-keyed dict produced by ``SatelliteRepository`` after
        the snake_case backend refactor.
        """

        def _get(name: str, default=None):
            if isinstance(satellite, dict):
                return satellite.get(name, default)
            return getattr(satellite, name, default)

        proxy_regions_raw = _get("proxy_regions", []) or []
        proxy_regions = []
        for pr in proxy_regions_raw:
            if isinstance(pr, dict):
                proxy_regions.append(
                    {
                        "region": pr.get("region", ""),
                        "proxyLambdaArn": pr.get("proxy_lambda_arn"),
                        "transferBucket": pr.get("transfer_bucket"),
                        "availableServices": pr.get("available_services", []),
                        "status": pr.get("status", "pending"),
                    }
                )
            else:
                proxy_regions.append(
                    {
                        "region": pr.region,
                        "proxyLambdaArn": pr.proxy_lambda_arn,
                        "transferBucket": pr.transfer_bucket,
                        "availableServices": pr.available_services,
                        "status": pr.status,
                    }
                )

        layers_raw = _get("layers") or {}

        return cls(
            satellite_id=_get("satellite_id", ""),
            tenant_id=_get("tenant_id", ""),
            region=_get("region", ""),
            account_id=_get("account_id", ""),
            display_name=_get("display_name", "") or "",
            description=_get("description", "") or "",
            type=str(_get("type", "")),
            status=str(_get("status", "pending")),
            managed_by=_get("managed_by", "app") or "app",
            provisioning_role_arn=_get("provisioning_role_arn"),
            execution_role_arn=_get("execution_role_arn"),
            external_id=_get("external_id"),
            deployed_stack_version=_get("deployed_stack_version"),
            event_bus_arn=_get("event_bus_arn"),
            artifact_bucket=_get("artifact_bucket"),
            pipeline_io_bucket=_get("pipeline_io_bucket"),
            layers=dict(layers_raw) if layers_raw else {},
            layer_sync_status=str(_get("layer_sync_status", "current")),
            artifact_sync_status=str(_get("artifact_sync_status", "current")),
            proxy_regions=proxy_regions,
            active_connectors=int(_get("active_connectors", 0) or 0),
            active_pipelines=int(_get("active_pipelines", 0) or 0),
            created_by=_get("created_by", "") or "",
            created_at=_get("created_at", "") or "",
            updated_at=_get("updated_at", "") or "",
        )


class RegistrationResponse(BaseResponse):
    """Response model for a cross-account registration."""

    registration_id: str
    tenant_id: str
    target_account_id: str
    regions: list[str] = Field(default_factory=list)
    enabled_services: list[str] = Field(default_factory=list)
    external_id: str = ""
    template_version: str = "1.1.0"
    template_generated_at: str = ""
    template_url: str | None = None
    template_expires_at: str | None = None
    trust_role_arn: str | None = None
    execution_role_arn: str | None = None
    validated_at: str | None = None
    deployed_stack_version: str | None = None
    status: str = "pending"

    @classmethod
    def from_domain(cls, registration) -> "RegistrationResponse":
        """Convert a CrossAccountRegistration domain model OR repo dict to a response.

        Accepts either a ``CrossAccountRegistration`` Pydantic instance (legacy
        callers) or a snake_case-keyed dict produced by
        ``SatelliteRepository`` after the snake_case backend refactor.
        """

        def _get(name: str, default=None):
            if isinstance(registration, dict):
                return registration.get(name, default)
            return getattr(registration, name, default)

        return cls(
            registration_id=_get("registration_id", ""),
            tenant_id=_get("tenant_id", ""),
            target_account_id=_get("target_account_id", ""),
            regions=list(_get("regions", []) or []),
            enabled_services=list(_get("enabled_services", []) or []),
            external_id=_get("external_id", "") or "",
            template_version=_get("template_version", "1.1.0") or "1.1.0",
            template_generated_at=_get("template_generated_at", "") or "",
            template_url=_get("template_url"),
            template_expires_at=_get("template_expires_at"),
            trust_role_arn=_get("trust_role_arn"),
            execution_role_arn=_get("execution_role_arn"),
            validated_at=_get("validated_at"),
            deployed_stack_version=_get("deployed_stack_version"),
            status=str(_get("status", "pending")),
        )


# =============================================================================
# Theme Policy (per-tenant)
# =============================================================================
#
# Field names are camelCase to match the frontend's ``OrgThemePolicy`` /
# ``TenantBranding`` types verbatim (``frontend/src/config/theme-types.ts``).
# Every key is always emitted — the client treats these as required, using
# ``null`` for "no asset" and ``""`` for unset text.


class TenantBrandingModel(BaseModel):
    """Per-tenant branding assets."""

    faviconUrl: str | None = None
    smallLogoUrl: str | None = None
    fullLogoUrl: str | None = None
    logoAltText: str = ""
    orgDisplayName: str = ""


class ThemePolicyResponse(BaseResponse):
    """Response model for a tenant's theme policy."""

    tenantId: str
    defaultThemeId: str
    defaultColorMode: str
    defaultReduceEffects: bool
    lockedPrimaryColor: str | None = None
    hiddenBuiltInThemes: list[str] = Field(default_factory=list)
    branding: TenantBrandingModel = Field(default_factory=TenantBrandingModel)

    @classmethod
    def from_domain(cls, policy, tenant_id: str) -> "ThemePolicyResponse":
        """Convert a ThemePolicy domain model to a response."""
        branding = policy.branding
        return cls(
            tenantId=tenant_id,
            defaultThemeId=policy.default_theme_id,
            defaultColorMode=policy.default_color_mode,
            defaultReduceEffects=policy.default_reduce_effects,
            lockedPrimaryColor=policy.locked_primary_color,
            hiddenBuiltInThemes=list(policy.hidden_built_in_themes),
            branding=TenantBrandingModel(
                faviconUrl=branding.favicon_url,
                smallLogoUrl=branding.small_logo_url,
                fullLogoUrl=branding.full_logo_url,
                logoAltText=branding.logo_alt_text,
                orgDisplayName=branding.org_display_name,
            ),
        )


class UpdateThemePolicyRequest(BaseRequest):
    """Partial update for a tenant's theme policy.

    All fields optional: the admin UI saves org defaults and branding
    independently, so unset keys must be preserved server-side. Use
    ``model_dump(exclude_unset=True)`` to distinguish "not supplied" from an
    explicit ``null`` (``lockedPrimaryColor`` is legitimately nullable).
    """

    defaultThemeId: str | None = Field(default=None, min_length=1, max_length=128)
    defaultColorMode: str | None = Field(default=None, pattern=r"^(light|dark)$")
    defaultReduceEffects: bool | None = None
    lockedPrimaryColor: str | None = None
    hiddenBuiltInThemes: list[str] | None = None
    branding: TenantBrandingModel | None = None
