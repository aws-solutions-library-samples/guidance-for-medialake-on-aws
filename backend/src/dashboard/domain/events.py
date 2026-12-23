"""Dashboard domain events — pure Python, no AWS imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class DashboardCreated:
    """Published when a personal dashboard is created."""

    dashboard_id: str = ""
    tenant_id: str = ""
    name: str = ""
    widget_count: int = 0
    copied_from: str = ""
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="DashboardCreated", init=False)

    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "dashboard",
        "resource_id": "dashboard_id",
        "resource_label": "name",
    }


@dataclass
class DashboardDeleted:
    """Published when a personal dashboard is deleted."""

    dashboard_id: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="DashboardDeleted", init=False)

    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "dashboard",
        "resource_id": "dashboard_id",
    }


@dataclass
class DashboardLayoutUpdated:
    """Published when a dashboard's layout is saved, reset, or set as default."""

    dashboard_id: str = ""
    tenant_id: str = ""
    widget_count: int = 0
    action: str = ""  # "save" | "reset" | "set-default"
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="DashboardLayoutUpdated", init=False)

    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "dashboard",
        "resource_id": "dashboard_id",
    }


@dataclass
class WidgetAdded:
    """Published when a widget is added to a dashboard."""

    dashboard_id: str = ""
    tenant_id: str = ""
    widget_id: str = ""
    widget_type: str = ""
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="WidgetAdded", init=False)

    activity: ClassVar[dict] = {
        "action": "added",
        "resource_type": "widget",
        "resource_id": "widget_id",
    }


@dataclass
class WidgetRemoved:
    """Published when a widget is removed from a dashboard."""

    dashboard_id: str = ""
    tenant_id: str = ""
    widget_id: str = ""
    widget_type: str = ""
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="WidgetRemoved", init=False)

    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "widget",
        "resource_id": "widget_id",
    }


@dataclass
class TenantStandardUpdated:
    """Published when the tenant standard dashboard is created or updated."""

    tenant_id: str = ""
    version: int = 0
    allow_user_customization: bool = True
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="TenantStandardUpdated", init=False)

    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "tenant_standard_dashboard",
    }


@dataclass
class TenantStandardRemoved:
    """Published when the tenant standard dashboard is deleted."""

    tenant_id: str = ""
    last_version: int = 0
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="TenantStandardRemoved", init=False)

    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "tenant_standard_dashboard",
    }


@dataclass
class PlatformDefaultUpdated:
    """Published when the platform default dashboard is updated."""

    #: EventsV2 group: none. Platform-wide and rare; consumers compare ``version``.
    event_group_by: ClassVar[str | None] = None

    version: int = 0
    allow_tenant_standard: bool = True
    allow_user_customization: bool = True
    source: str = field(default="media-lake.dashboard", init=False)
    detail_type: str = field(default="PlatformDefaultUpdated", init=False)

    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "platform_default_dashboard",
    }
