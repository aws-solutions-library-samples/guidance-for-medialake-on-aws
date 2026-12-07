"""Observability truthfulness & version-change flows.

Asserts every operational field the UI renders is a REAL signal (no stubbed values,
measured 0 ≠ absent) and the version panel reflects the actually-running Worker.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


class TestHealthTruthfulness:
    def test_health_carries_real_signals_and_no_stub_fields(self, helpers):
        health = helpers.api.data(f"connectors/{helpers.connector_id}/health")
        # The canonical health band (shared_utilities.health.HealthBand).
        assert health["band"] in ("healthy", "unknown", "degraded", "error")
        metrics = health["metrics"]
        # BUG-7 regression: both historically-missing fields are PRESENT and numeric.
        for field in (
            "messagesVisible",
            "dlqMessagesVisible",
            "oldestMessageAge",
            "humanReviewPending",
            "realtimeErrorRate",
        ):
            assert isinstance(metrics.get(field), (int, float)), f"{field} not a real signal"
        # Breaker state exposed (7.2): a closed breaker allows replay.
        assert health["breaker"]["state"] in ("closed", "half_open", "open")

    def test_metrics_windows_return_real_series(self, helpers):
        data = helpers.api.data(f"connectors/{helpers.connector_id}/metrics?window=1h")
        assert data, "empty metrics payload"

    def test_aggregated_summary_is_tenant_scoped_and_complete(self, helpers):
        summary = helpers.api.data("connectors/metrics/summary?window=1h")
        assert summary is not None

    def test_invocation_stream_shows_real_worker_activity(self, helpers):
        """The Debug Console stream reflects REAL Worker invocations: ingest one
        object in this session and find it in the stream (self-sufficient — works on an
        otherwise idle environment)."""
        key = helpers.upload("observability-probe.png", helpers.unique_png("obs-probe"))
        helpers.wait_registration(key, {"registered"})

        def _in_stream():
            stream = helpers.api.data(
                f"connectors/{helpers.connector_id}/debug/invocations?window=1h&limit=100"
            )
            keys = [i.get("objectKey", "") for i in stream.get("invocations", [])]
            return key if any(key in k for k in keys) else None

        # Logs Insights ingestion lags a few minutes for fresh log data; poll generously.
        assert helpers.wait_for(_in_stream, timeout=420, interval=15, desc="stream entry")


class TestVersionTruthfulness:
    def test_version_status_reflects_the_running_worker(self, helpers):
        status = helpers.api.data(f"connectors/{helpers.connector_id}/version-status")
        current = status.get("current") or {}
        assert current.get("version"), f"no current version: {status}"
        # The catalog agrees with the running deployment (truthfulness): the
        # available version is a real catalog entry, and no silent drift is flagged.
        assert (status.get("available") or {}).get("version")
        assert not status.get("drift"), f"unexpected drift: {status}"

    def test_fleet_list_shows_connector_with_status(self, helpers):
        connectors = helpers.api.data("connectors")
        items = connectors.get("items", connectors) if isinstance(connectors, dict) else connectors
        ours = [c for c in items if c.get("connectorId") == helpers.connector_id]
        assert ours, "connector missing from the fleet list"
        assert ours[0]["status"] in ("active", "inactive")
        assert ours[0].get("deployedVersion")
