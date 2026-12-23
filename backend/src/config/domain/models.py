"""Config domain models — pure Python, no AWS imports.

Defines domain models for system settings, onboarding and theme policy.

Per the snake_case backend refactor spec (Config is a Simple_Domain), these
models inherit from ``InternalModel`` and do not need a
``from_dynamo_item()`` classmethod — callers hydrate via
``Model.model_validate(item)`` directly from snake_case-keyed DynamoDB items.
Structural keys (``PK``, ``SK``, ``GSI*PK``/``GSI*SK``, ``entity_type``) are
dropped by ``InternalModel.model_config.extra = "ignore"``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from shared_utilities.models import InternalModel


class BucketConfig(InternalModel):
    """S3 bucket configuration."""

    thumbnails: str = ""
    processing: str = ""


class TenantDefaultSettings(InternalModel):
    """The tenant settings new tenants start with (the ``tenant_defaults`` map)."""

    api_keys_enabled: bool = True
    #: Reference libraries: off until a tenant opts in.
    voice_library: bool = False
    character_library: bool = False
    style_library: bool = False


class SystemSettings(InternalModel):
    """System settings domain entity."""

    buckets: BucketConfig = Field(default_factory=BucketConfig)
    tenant_defaults: TenantDefaultSettings = Field(default_factory=TenantDefaultSettings)
    default_tenant_id: str = "default"


class SystemOnboardingState(InternalModel):
    """Platform-level system-setup walkthrough state (single global record).

    Tracks whether platform administrators have completed (or dismissed) the
    one-time system-setup walkthrough for the whole deployment. This is distinct
    from the per-user product tour (which lives in the ``me/settings``
    ``onboarding`` namespace). ``version`` is the content version — bump it to
    re-surface the walkthrough after new setup steps are added.
    """

    status: Literal["pending", "completed", "dismissed"] = "pending"
    completed_steps: list[str] = Field(default_factory=list)
    version: int = 1
    # Org-wide kill switch for the onboarding experience. When False, platform
    # admins have turned off the welcome modal + guided tours for everyone. This
    # record is readable by all authenticated users (so the client can gate the
    # per-user product tour) and writable only by platform admins.
    enabled: bool = True
    completed_by: str | None = None
    completed_at: str | None = None
    updated_at: str | None = None


class CostConfirmation(InternalModel):
    """Whether a run must be confirmed when its estimated cost crosses a threshold."""

    enabled: bool = True
    threshold_usd: float = 1.0


class TenantPolicy(InternalModel):
    """A tenant's own feature policy — what Config answers to EVERY user of the tenant.

    Owned by the tenant's administrators and readable by anyone in the tenant
    (the Tenants record needs ``platform.tenants:read``,
    so an ordinary user could never learn that a flag was on). A library flag left
    ``None`` inherits the platform default from :class:`SystemSettings`; the
    cost-confirmation setting is always the tenant's own.
    """

    voice_library: bool | None = None
    character_library: bool | None = None
    style_library: bool | None = None
    cost_confirmation: CostConfirmation = Field(default_factory=CostConfirmation)
    updated_by: str | None = None
    updated_at: str | None = None

    def effective(self, defaults: TenantDefaultSettings) -> EffectiveTenantPolicy:
        """The policy with every inherited flag resolved against the platform defaults."""
        return EffectiveTenantPolicy(
            voice_library=(
                defaults.voice_library if self.voice_library is None else self.voice_library
            ),
            character_library=(
                defaults.character_library
                if self.character_library is None
                else self.character_library
            ),
            style_library=(
                defaults.style_library if self.style_library is None else self.style_library
            ),
            cost_confirmation=self.cost_confirmation,
            updated_by=self.updated_by,
            updated_at=self.updated_at,
        )


class EffectiveTenantPolicy(InternalModel):
    """A :class:`TenantPolicy` with no inherited (``None``) flags left."""

    voice_library: bool = False
    character_library: bool = False
    style_library: bool = False
    cost_confirmation: CostConfirmation = Field(default_factory=CostConfirmation)
    updated_by: str | None = None
    updated_at: str | None = None


class TenantOnboardingPolicy(InternalModel):
    """A tenant's onboarding policy — whether onboarding prompts appear for its users.

    Distinct from :class:`SystemOnboardingState`, which is ONE deployment-wide
    record (platform setup progress + the platform-level kill switch). This is per
    tenant and owned by the tenant's own administrators: when ``enabled`` is
    False, no user of the tenant sees the welcome dialog or first-visit tour
    offers. Tours, the Setup page and the guide stay reachable on request — the
    policy switches off what appears UNINVITED, not help itself.
    """

    enabled: bool = True
    updated_by: str | None = None
    updated_at: str | None = None


class TenantBranding(InternalModel):
    """Per-tenant branding assets surfaced in the app shell.

    URL fields are nullable (no asset configured); the text fields default to
    empty strings so the API always returns every key, which the frontend's
    ``TenantBranding`` type requires.
    """

    favicon_url: str | None = None
    small_logo_url: str | None = None
    full_logo_url: str | None = None
    logo_alt_text: str = ""
    org_display_name: str = ""


class ThemePolicy(InternalModel):
    """Per-tenant theme policy (single record per tenant).

    Constrains which themes users may select and supplies the org defaults.
    Absent record => this model's defaults, so reads never 404 (the client
    bootstraps its theme runtime from this document on every page load).

    ``default_theme_id`` intentionally defaults to ``slate`` to match the
    frontend store's product default (``stores/themeStore.ts``). Note the admin
    settings page currently falls back to ``aurora`` instead — that is a known
    frontend inconsistency, not a contract this model should mirror.
    """

    default_theme_id: str = "slate"
    default_color_mode: Literal["light", "dark"] = "dark"
    default_reduce_effects: bool = False
    locked_primary_color: str | None = None
    hidden_built_in_themes: list[str] = Field(default_factory=list)
    branding: TenantBranding = Field(default_factory=TenantBranding)
    updated_at: str | None = None
    updated_by: str | None = None
