"""Unit tests for the cold invocation archive reader.

The properties that matter: every query is tenant-scoped (a bug that dropped the
filter must return nothing, not another tenant's rows), timestamp bounds become
PARTITION bounds so Iceberg prunes rather than scanning the table, Athena's all-text
rows are coerced back to typed values, and a failed query surfaces rather than
becoming an empty page — because the caller reads "no rows" as "nothing was ever
recorded".

"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

_ENV = {
    "COLD_NAMESPACE": "m2_dev_models_invocations",
    "COLD_WORKGROUP": "m2-dev-models-cold",
    "COLD_CATALOG": "s3tablescatalog/m2-dev-cold",
    "COLD_PARTITION_GRANULARITY": "day",
}


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch):
    for key, value in _ENV.items():
        monkeypatch.setenv(key, value)
    from models.workers.invocations_archiver import archive_reader as mod

    mod._cold_store = None
    store = MagicMock()
    store.select.return_value = []
    monkeypatch.setattr(mod, "cold_store", lambda: store)
    return mod, store


def _row(**overrides: object) -> dict:
    row: dict = {
        "tenant_id": "t-1",
        "domain": "models",
        "invocation_id": "i-1",
        "scope_id": "claude-sonnet-4-5",
        "status": "SUCCEEDED",
        "started_at": "2026-08-29T04:00:11.000+00:00",
        "completed_at": "2026-08-29T04:00:12.500+00:00",
        "duration_ms": "1500",
        "error_code": None,
        "source_service": "models-api",
        "usage": '{"input_tokens":100}',
        "cost": '{"totalCost":"0.001"}',
        "log_ref_bucket": None,
        "log_ref_key": None,
        "log_ref_size_bytes": None,
    }
    row.update(overrides)  # type: ignore[arg-type]
    return row


class TestTenantScoping:
    def test_the_tenant_filter_is_always_applied(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        assert store.select.call_args.kwargs["equals"]["tenant_id"] == "t-1"

    def test_a_missing_tenant_is_refused(self, reader) -> None:
        """An archive read is always tenant-scoped; without one the query would be
        cross-tenant."""
        mod, _ = reader
        with pytest.raises(ValueError, match="tenantId is required"):
            mod.handler({}, MagicMock())


class TestPartitionPruning:
    def test_since_becomes_a_partition_lower_bound(self, reader) -> None:
        """Filtering the partition column is what lets Iceberg prune whole
        partitions instead of scanning the table."""
        mod, store = reader
        mod.handler({"tenantId": "t-1", "since": "2026-08-01T00:00:00.000+00:00"}, MagicMock())
        at_least = store.select.call_args.kwargs["at_least"]
        assert at_least["started_date"] == "2026-08-01"

    def test_the_timestamp_predicate_is_kept_as_well(self, reader) -> None:
        """A partition is coarser than the requested window, so without the
        timestamp bound the page would include rows just outside it."""
        mod, store = reader
        mod.handler({"tenantId": "t-1", "since": "2026-08-15T12:00:00.000+00:00"}, MagicMock())
        at_least = store.select.call_args.kwargs["at_least"]
        assert at_least["started_at"] == "2026-08-15T12:00:00.000+00:00"

    def test_until_becomes_an_upper_bound(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1", "until": "2026-08-20T00:00:00.000+00:00"}, MagicMock())
        at_most = store.select.call_args.kwargs["at_most"]
        assert at_most["started_date"] == "2026-08-20"

    def test_no_bounds_when_no_window_is_given(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        assert store.select.call_args.kwargs["at_least"] == {}
        assert store.select.call_args.kwargs["at_most"] == {}


class TestFilters:
    def test_the_model_narrows_the_scope(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1", "modelId": "m-1"}, MagicMock())
        assert store.select.call_args.kwargs["equals"]["scope_id"] == "m-1"

    def test_status_is_passed_through(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1", "status": "FAILED"}, MagicMock())
        assert store.select.call_args.kwargs["equals"]["status"] == "FAILED"

    def test_it_orders_newest_first(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        assert store.select.call_args.kwargs["order_by"] == "started_at"
        assert store.select.call_args.kwargs["descending"] is True

    def test_the_limit_is_capped(self, reader) -> None:
        """An archive read scans a table holding the whole history."""
        mod, _ = reader
        with pytest.raises(ValueError, match="between 1 and 200"):
            mod.handler({"tenantId": "t-1", "limit": 5000}, MagicMock())

    def test_the_default_limit_is_applied(self, reader) -> None:
        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        assert store.select.call_args.kwargs["limit"] == 50


class TestRowCoercion:
    """Athena returns every cell as text."""

    def _item(self, reader, **row_overrides: object) -> dict:
        mod, store = reader
        store.select.return_value = [_row(**row_overrides)]
        return mod.handler({"tenantId": "t-1"}, MagicMock())["items"][0]

    def test_json_columns_are_parsed_back(self, reader) -> None:
        item = self._item(reader)
        assert item["usage"] == {"input_tokens": 100}
        assert item["cost"] == {"totalCost": "0.001"}

    def test_numerics_are_coerced(self, reader) -> None:
        item = self._item(reader)
        assert item["durationMs"] == 1500
        assert isinstance(item["durationMs"], int)

    def test_a_malformed_json_column_does_not_lose_the_row(self, reader) -> None:
        """The row's identity and outcome are still worth returning; one bad usage
        value should not hide an invocation from an operator looking for it."""
        item = self._item(reader, usage="{not json")
        assert item["usage"] is None
        assert item["invocationId"] == "i-1"
        assert item["status"] == "SUCCEEDED"

    def test_a_log_ref_is_assembled_when_present(self, reader) -> None:
        item = self._item(
            reader, log_ref_bucket="b", log_ref_key="k/1.json", log_ref_size_bytes="900000"
        )
        assert item["logRef"] == {"bucket": "b", "key": "k/1.json", "sizeBytes": 900000}

    def test_no_log_ref_key_when_absent(self, reader) -> None:
        assert "logRef" not in self._item(reader)

    def test_the_model_is_surfaced_as_model_id(self, reader) -> None:
        """`scope_id` is the conformed spelling; the API says modelId because that is
        what it means for this domain."""
        assert self._item(reader)["modelId"] == "claude-sonnet-4-5"


class TestTheResponse:
    def test_it_reports_the_archive_tier(self, reader) -> None:
        """So the API can pass the tier straight through rather than deriving it in
        a second place where the two could disagree."""
        mod, _ = reader
        assert mod.handler({"tenantId": "t-1"}, MagicMock())["searchedTier"] == "archive"

    def test_it_returns_no_cursor(self, reader) -> None:
        """Athena has no stable resume token, and emulating one with OFFSET re-scans
        everything before it — so saying so beats a cursor that quietly costs a full
        re-scan per page."""
        mod, _ = reader
        assert mod.handler({"tenantId": "t-1"}, MagicMock())["nextCursor"] is None

    def test_a_failed_query_surfaces_rather_than_reading_as_empty(self, reader) -> None:
        """The caller treats "no rows" as "nothing was ever recorded", so a failure
        reported as empty is a WRONG answer rather than a missing one."""
        from shared_utilities.cold_store import ColdStoreError

        mod, store = reader
        store.select.side_effect = ColdStoreError("athena said no")
        with pytest.raises(ColdStoreError):
            mod.handler({"tenantId": "t-1"}, MagicMock())

    def test_an_empty_result_is_an_empty_item_list(self, reader) -> None:
        mod, _ = reader
        result = mod.handler({"tenantId": "t-1"}, MagicMock())
        assert result["items"] == []
        assert result["searchedTier"] == "archive"


class TestProjection:
    def test_only_declared_columns_are_projected(self, reader) -> None:
        from models.workers.invocations_archiver.cold_mappings import (
            INVOCATIONS_COLUMN_TYPES,
        )

        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        projected = set(store.select.call_args.kwargs["columns"])
        assert projected <= set(INVOCATIONS_COLUMN_TYPES)

    def test_caller_context_is_omitted_but_row_fields_are_kept(self, reader) -> None:
        """caller_context is not shown in a list, so it stays out of the scan. Cost and
        attributes ARE shown per row (price; provider and model), so an archived row
        without them renders blank next to a live one."""
        mod, store = reader
        mod.handler({"tenantId": "t-1"}, MagicMock())
        columns = store.select.call_args.kwargs["columns"]
        assert "caller_context" not in columns
        assert {"cost", "attributes"} <= set(columns)
