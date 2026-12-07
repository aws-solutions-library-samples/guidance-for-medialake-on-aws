"""Tests for the agents archive reader.

The read mechanism is tested once in ``test_invocation_cold_read``. What is worth
pinning HERE is the wiring — that this reader points at the agents export, names its
scope an agent, and does not turn a failed query into an empty page.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

COLD_ENV = {
    "COLD_NAMESPACE": "mlake_dev_agents_invocations",
    "COLD_TABLE": "invocations",
    "COLD_WORKGROUP": "mlake-dev-agents-invocations-cold",
    "COLD_CATALOG": "s3tablescatalog/mlake-dev-cold",
}


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch):
    for key, value in COLD_ENV.items():
        monkeypatch.setenv(key, value)
    from invocations_archiver import archive_reader as mod

    monkeypatch.setattr(mod, "_cold_store", None)
    store = MagicMock()
    store.select.return_value = []
    monkeypatch.setattr(mod, "cold_store", lambda: store)
    return mod, store


class TestItReadsTheAgentsExport:
    def test_the_scope_is_named_an_agent(self, reader) -> None:
        """The cold column is scope_id so one cross-domain template reads every
        export; this API calls it what it scopes."""
        mod, store = reader
        store.select.return_value = [
            {
                "invocation_id": "inv-1",
                "scope_id": "agent-7",
                "status": "SUCCEEDED",
                "started_at": "2026-08-29T04:00:00.000+00:00",
                "duration_ms": "1200",
            }
        ]
        result = mod.handler({"tenantId": "t-1"}, MagicMock())
        assert result["items"][0]["agentId"] == "agent-7"
        assert "modelId" not in result["items"][0]

    def test_it_filters_by_agent_when_asked(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1", "agentId": "agent-7"}, MagicMock())
        assert store.select.call_args.kwargs["equals"]["scope_id"] == "agent-7"

    def test_the_tenant_is_always_applied(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        assert store.select.call_args.kwargs["equals"]["tenant_id"] == "t-1"

    def test_it_refuses_an_untenanted_read(self, reader) -> None:
        mod, _ = reader
        with pytest.raises(ValueError, match="tenantId"):
            mod.handler({}, MagicMock())

    def test_it_reports_the_archive_tier(self, reader) -> None:
        mod, _ = reader
        assert mod.handler({"tenantId": "t-1"}, MagicMock())["searchedTier"] == "archive"

    def test_it_reads_newest_first(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        kwargs = store.select.call_args.kwargs
        assert kwargs["order_by"] == "started_at"
        assert kwargs["descending"] is True


class TestFailuresAreNotHiddenAsEmpty:
    def test_a_cold_store_failure_propagates(self, reader) -> None:
        """The caller reads "no rows" as "nothing was ever recorded", so a failed query
        reported as empty is a WRONG answer rather than a missing one — and the tier
        signal would then claim the archive had been searched when it had not."""
        from shared_utilities.cold_store import ColdStoreError

        mod, store = reader
        store.select.side_effect = ColdStoreError("athena said no")
        with pytest.raises(ColdStoreError):
            mod.handler({"tenantId": "t-1"}, MagicMock())


class TestItPointsAtTheRightTable:
    def test_the_cold_store_is_built_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """So the reader cannot be pointed at a table the deployed export does not
        have, and the catalog keeps the s3tablescatalog/<bucket> form a bare catalog
        name would break."""
        for key, value in COLD_ENV.items():
            monkeypatch.setenv(key, value)
        from invocations_archiver import archive_reader as mod

        monkeypatch.setattr(mod, "_cold_store", None)
        captured: dict = {}

        class FakeStore:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        monkeypatch.setattr(mod, "AthenaIcebergColdStore", FakeStore)
        mod.cold_store()

        assert captured["database"] == COLD_ENV["COLD_NAMESPACE"]
        assert captured["table"] == "invocations"
        assert captured["workgroup"] == COLD_ENV["COLD_WORKGROUP"]
        assert captured["catalog"].startswith("s3tablescatalog/")

    def test_it_uses_the_same_projection_as_the_archiver(self) -> None:
        """The reader and writer must agree on the table's shape, so both take it from
        one place — a second copy is how a column added to the write side goes
        unreadable."""
        from invocations_archiver import archive_reader, handler

        assert archive_reader.PROJECTION is handler.PROJECTION
