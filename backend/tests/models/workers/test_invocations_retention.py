"""Unit tests for cold invocation retention.

The important properties are that it is OFF unless configured (history is an audit
trail, and a job that silently began deleting it would be the wrong default), that
the bound is computed at the stored column's granularity, and that the delete targets
the partition column so Iceberg prunes whole partitions.

"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

_ENV = {
    "COLD_NAMESPACE": "m2_dev_models_invocations",
    "COLD_WORKGROUP": "m2-dev-models-cold",
    "COLD_CATALOG": "s3tablescatalog/m2-dev-cold",
    "COLD_PARTITION_GRANULARITY": "day",
}

NOW = datetime(2026, 8, 29, 4, 0, 0, tzinfo=UTC)


@pytest.fixture
def retention(monkeypatch: pytest.MonkeyPatch):
    for key, value in _ENV.items():
        monkeypatch.setenv(key, value)
    from models.workers.invocations_archiver import retention as mod

    mod._cold_store = None
    store = MagicMock()
    monkeypatch.setattr(mod, "cold_store", lambda: store)
    return mod, store


class TestDisabledByDefault:
    def test_zero_days_expires_nothing(self, retention, monkeypatch) -> None:
        """0 means never expire, matching the platform's cold_days default."""
        mod, store = retention
        monkeypatch.setenv("COLD_RETENTION_DAYS", "0")
        result = mod.handler({}, MagicMock())
        assert result == {"expired": False, "reason": "disabled"}
        store.delete_before.assert_not_called()

    def test_an_unset_value_expires_nothing(self, retention, monkeypatch) -> None:
        mod, store = retention
        monkeypatch.delenv("COLD_RETENTION_DAYS", raising=False)
        assert mod.handler({}, MagicMock())["expired"] is False
        store.delete_before.assert_not_called()

    def test_a_negative_value_expires_nothing(self, retention, monkeypatch) -> None:
        mod, store = retention
        monkeypatch.setenv("COLD_RETENTION_DAYS", "-5")
        assert mod.handler({}, MagicMock())["expired"] is False
        store.delete_before.assert_not_called()


class TestTheBound:
    def test_the_bound_is_at_the_configured_granularity(self, retention) -> None:
        """Comparing an hour-precision bound against a day-granularity column would
        expire a partial partition on a string comparison."""
        mod, _ = retention
        assert mod.retention_bound(days=30, granularity="day", now=NOW) == "2026-07-30"

    def test_hour_granularity(self, retention) -> None:
        mod, _ = retention
        assert mod.retention_bound(days=1, granularity="hour", now=NOW) == "2026-08-28T04"

    def test_month_granularity(self, retention) -> None:
        mod, _ = retention
        assert mod.retention_bound(days=90, granularity="month", now=NOW) == "2026-05"


class TestTheDelete:
    def test_it_targets_the_partition_column(self, retention, monkeypatch) -> None:
        """Comparing the PARTITION column rather than the full timestamp is what
        lets Iceberg prune whole partitions instead of rewriting rows."""
        mod, store = retention
        monkeypatch.setenv("COLD_RETENTION_DAYS", "30")
        mod.handler({}, MagicMock())
        assert store.delete_before.call_args.kwargs["column"] == "started_date"

    def test_it_passes_the_computed_bound(self, retention, monkeypatch) -> None:
        mod, store = retention
        monkeypatch.setenv("COLD_RETENTION_DAYS", "30")
        result = mod.handler({}, MagicMock())
        assert store.delete_before.call_args.kwargs["value"] == result["before"]

    def test_a_failing_delete_propagates(self, retention, monkeypatch) -> None:
        """A silent failure would let history grow unbounded while reporting
        success, so the schedule's own retry and alarm must see it."""
        mod, store = retention
        monkeypatch.setenv("COLD_RETENTION_DAYS", "30")
        store.delete_before.side_effect = RuntimeError("athena said no")
        with pytest.raises(RuntimeError):
            mod.handler({}, MagicMock())
