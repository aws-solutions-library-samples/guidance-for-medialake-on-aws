"""Tests for dashboard.domain.realtime — layout-updated realtime publishing.

Migrated from the notifications dashboard-realtime suite when the mapping moved
into the dashboard domain (WST-1). The dashboard now publishes a
``RealtimePublishRequested`` envelope through the shared transport instead of a
bespoke fan-out Lambda.
"""

from __future__ import annotations

from unittest.mock import patch

from dashboard.domain import realtime


class TestPublishLayoutUpdated:
    def test_publishes_to_user_channel_with_minimal_payload(self):
        with patch.object(realtime, "publish_realtime") as pub:
            realtime.publish_layout_updated(
                tenant_id="t-1", user_id="u-1", dashboard_id="d-1", action="save"
            )
        pub.assert_called_once()
        kwargs = pub.call_args.kwargs
        assert kwargs["tenant_id"] == "t-1"
        assert kwargs["channels"] == ["dashboard:user:u-1"]
        assert kwargs["message_type"] == "DashboardLayoutUpdated"
        assert kwargs["payload"] == {
            "type": "DashboardLayoutUpdated",
            "dashboard_id": "d-1",
            "action": "save",
        }

    def test_no_publish_without_identity(self):
        with patch.object(realtime, "publish_realtime") as pub:
            realtime.publish_layout_updated(
                tenant_id="", user_id="u-1", dashboard_id="d-1", action="save"
            )
            realtime.publish_layout_updated(
                tenant_id="t-1", user_id="", dashboard_id="d-1", action="save"
            )
            realtime.publish_layout_updated(
                tenant_id="t-1", user_id="u-1", dashboard_id="", action="save"
            )
        pub.assert_not_called()
