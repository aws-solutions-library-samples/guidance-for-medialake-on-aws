"""The ``ConnectorHealthChanged`` event contract.

The health-band *recording* this module used to cover is gone. ``GET
/connectors/{id}/health`` computed a band and then persisted it, plus emitted an
event, as a side effect of being read. The persisted band had exactly one reader —
the same GET, on its next call — so the write existed only to feed its own
dedupe condition. A read endpoint that mutates the record it reports on is
indefensible regardless of what consumed the result, and nothing consumed it.

CloudWatch alarms are the push path now. The event type survives because the
SNS-driven alarm worker (``connectors/workers/health/handler.py``) still emits it on
a real alarm state change, so its shape is still worth pinning.
"""

from __future__ import annotations

from connectors.domain.events import ConnectorHealthChanged

TENANT = "tenant-1"
CONNECTOR = "conn-1"


class TestConnectorHealthChangedEvent:
    def test_event_shape(self):
        event = ConnectorHealthChanged(
            connector_id=CONNECTOR,
            tenant_id=TENANT,
            previous_status="healthy",
            new_status="degraded",
            reason="dlq>0",
            changed_at="t0",
        )
        assert event.source == "media-lake.connectors"
        assert event.detail_type == "ConnectorHealthChanged"
        assert event.new_status == "degraded"


class TestHealthGetIsSideEffectFree:
    """A GET must not write. Pinned so the transition write cannot creep back in."""

    def test_repository_exposes_no_health_band_writer(self):
        from connectors.api.repository import ConnectorRepository

        assert not hasattr(ConnectorRepository, "record_health_transition")

    def test_health_route_module_does_not_write_a_band(self):
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[3]
            / "src"
            / "connectors"
            / "api"
            / "routes"
            / "manage_health.py"
        ).read_text()
        assert "record_health_transition" not in source
        assert "health_band" not in source
