"""Dashboard Service constants."""

from __future__ import annotations

# =============================================================================
# Dashboard Service Constants
# =============================================================================


class DashboardServiceConstants:
    """Dashboard Service constants (events, routing).

    Named ``DashboardServiceConstants`` (like ``AgentsServiceConstants``) to
    avoid colliding with the ``DashboardService`` construct.
    """

    # Event source (EventBridge) — mirrors
    # ``shared_utilities.event_constants.EventSources.DASHBOARD``.
    EVENT_SOURCE = "media-lake.dashboard"

    class EventTypes:
        """Dashboard Service event detail-types (PascalCase).

        Mirrors ``shared_utilities.event_constants.EventTypes`` — the two MUST
        stay in sync (never hardcode these strings inline elsewhere).
        """

        DASHBOARD_CREATED = "DashboardCreated"
        DASHBOARD_DELETED = "DashboardDeleted"
        DASHBOARD_LAYOUT_UPDATED = "DashboardLayoutUpdated"
        WIDGET_ADDED = "WidgetAdded"
        WIDGET_REMOVED = "WidgetRemoved"
        TENANT_STANDARD_UPDATED = "TenantStandardUpdated"
        TENANT_STANDARD_REMOVED = "TenantStandardRemoved"
        PLATFORM_DEFAULT_UPDATED = "PlatformDefaultUpdated"
