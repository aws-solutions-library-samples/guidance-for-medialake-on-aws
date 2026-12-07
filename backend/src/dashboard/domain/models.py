"""Dashboard domain models — pure Python, no AWS imports."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel


class WidgetConfig(InternalModel):
    """A single widget placed on a dashboard."""

    id: str
    type: str
    config: dict[str, Any] = Field(default_factory=dict)


class LayoutItem(InternalModel):
    """A react-grid-layout item for one widget at one breakpoint."""

    i: str
    x: int
    y: int
    w: int
    h: int
    min_w: int | None = None
    min_h: int | None = None
    max_w: int | None = None
    max_h: int | None = None


class DashboardSource(InternalModel):
    """Provenance of a personal dashboard (what it was copied from)."""

    type: str  # "copy" | "tenant-standard" | "platform-default"
    id: str
    version: int


class DashboardLayouts(InternalModel):
    """Per-breakpoint layouts."""

    lg: list[LayoutItem] = Field(default_factory=list)
    md: list[LayoutItem] = Field(default_factory=list)
    sm: list[LayoutItem] = Field(default_factory=list)


class PersonalDashboard(InternalModel):
    """A user's personal dashboard.

    isDefault is computed from the DefaultPointer — never stored here.
    """

    dashboard_id: str
    tenant_id: str
    user_id: str
    name: str = ""
    description: str = ""
    widgets: list[WidgetConfig] = Field(default_factory=list)
    layouts: DashboardLayouts = Field(default_factory=DashboardLayouts)
    source: DashboardSource | None = None
    dismissed_governing_version: int | None = None
    version: int = 1
    created_at: str = ""
    updated_at: str = ""


class DefaultPointer(InternalModel):
    """Points at the user's default personal dashboard."""

    dashboard_id: str


class PlatformEnforcement(InternalModel):
    """Platform-level enforcement flags."""

    allow_tenant_standard: bool = True
    allow_user_customization: bool = True


class TenantEnforcement(InternalModel):
    """Tenant-level enforcement flags."""

    allow_user_customization: bool = True


class TenantStandard(InternalModel):
    """A tenant's standard dashboard definition."""

    tenant_id: str = ""
    widgets: list[WidgetConfig] = Field(default_factory=list)
    layouts: DashboardLayouts = Field(default_factory=DashboardLayouts)
    enforcement: TenantEnforcement = Field(default_factory=TenantEnforcement)
    version: int = 1
    last_modified_via: str = ""
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""


class PlatformDefault(InternalModel):
    """The platform-wide default dashboard definition."""

    widgets: list[WidgetConfig] = Field(default_factory=list)
    layouts: DashboardLayouts = Field(default_factory=DashboardLayouts)
    enforcement: PlatformEnforcement = Field(default_factory=PlatformEnforcement)
    version: int = 1
    last_modified_via: str = ""
    created_at: str = ""
    updated_at: str = ""
