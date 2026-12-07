"""Tests for the domain-agnostic archive read core.

The read side of ``invocation_cold``. Pins the properties that protect a cold query:
the tenant filter is mandatory, the limit is capped, timestamp bounds become PARTITION
bounds so Iceberg can prune, and Athena's all-text cells come back as real values.

``TestItIsDomainAgnostic`` drives it with two scope namings, which is the evidence a
second domain supplies only data.
"""

from __future__ import annotations

import pytest
from shared_utilities.invocation_cold import (
    ARCHIVE_LIST_COLUMNS,
    DEFAULT_ARCHIVE_LIMIT,
    MAX_ARCHIVE_LIMIT,
    ColdProjection,
    archive_partition_bounds,
    archive_row_to_item,
    read_archive,
)


def _partition_of(started_at: str, granularity: str) -> str:
    widths = {"month": 7, "day": 10, "hour": 13}
    return started_at[: widths[granularity]]


PROJECTION = ColdProjection(
    column_types={
        "tenant_id": "varchar",
        "domain": "varchar",
        "invocation_id": "varchar",
        "started_date": "varchar",
        "scope_id": "varchar",
        "status": "varchar",
        "started_at": "varchar",
        "completed_at": "varchar",
        "duration_ms": "bigint",
        "error_code": "varchar",
        "source_service": "varchar",
        "usage": "varchar",
        "cost": "varchar",
        "attributes": "varchar",
        "log_ref_bucket": "varchar",
        "log_ref_key": "varchar",
        "log_ref_size_bytes": "bigint",
    },
    partition_column="started_date",
    partition_of=_partition_of,
)


class FakeColdStore:
    """Records the select() it was asked to run and returns canned rows."""

    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = rows or []
        self.calls: list[dict] = []

    def select(self, **kwargs):
        self.calls.append(kwargs)
        return self.rows


def _row(**overrides) -> dict:
    row = {
        "tenant_id": "t-1",
        "domain": "models",
        "invocation_id": "inv-1",
        "scope_id": "scope-1",
        "status": "SUCCEEDED",
        "started_at": "2026-08-29T04:00:00.000+00:00",
        "completed_at": "2026-08-29T04:00:01.000+00:00",
        "duration_ms": "1000",
        "error_code": None,
        "source_service": "models",
        "usage": '{"input_tokens": 100}',
        "cost": '{"totalCost": "0.0001"}',
        "log_ref_bucket": None,
        "log_ref_key": None,
        "log_ref_size_bytes": None,
    }
    row.update(overrides)
    return row


class TestTenantScoping:
    def test_the_tenant_is_required(self) -> None:
        """An archive read without a tenant is not a broader read, it is a bug."""
        with pytest.raises(ValueError, match="tenantId"):
            read_archive({}, cold_store=FakeColdStore(), projection=PROJECTION, scope_key="modelId")

    def test_the_tenant_is_always_a_filter(self) -> None:
        """Applied on EVERY query, so a bug that dropped the scope returns no rows
        rather than another tenant's."""
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1"},
            cold_store=store,
            projection=PROJECTION,
            scope_key="modelId",
        )
        assert store.calls[0]["equals"]["tenant_id"] == "t-1"

    def test_a_blank_tenant_is_refused_not_treated_as_absent(self) -> None:
        with pytest.raises(ValueError, match="tenantId"):
            read_archive(
                {"tenantId": ""},
                cold_store=FakeColdStore(),
                projection=PROJECTION,
                scope_key="modelId",
            )


class TestTheLimit:
    def test_it_defaults(self) -> None:
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1"}, cold_store=store, projection=PROJECTION, scope_key="modelId"
        )
        assert store.calls[0]["limit"] == DEFAULT_ARCHIVE_LIMIT

    @pytest.mark.parametrize("limit", [0, -1, MAX_ARCHIVE_LIMIT + 1, 100_000])
    def test_an_out_of_range_limit_is_rejected_not_clamped(self, limit: int) -> None:
        """Rejected, so a caller asking for more than the cap learns it did not get
        what it asked for. Clamping silently returns a short page that reads as
        "there are only this many"."""
        with pytest.raises(ValueError, match="limit must be"):
            read_archive(
                {"tenantId": "t-1", "limit": limit},
                cold_store=FakeColdStore(),
                projection=PROJECTION,
                scope_key="modelId",
            )

    def test_the_cap_is_honoured_at_the_boundary(self) -> None:
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1", "limit": MAX_ARCHIVE_LIMIT},
            cold_store=store,
            projection=PROJECTION,
            scope_key="modelId",
        )
        assert store.calls[0]["limit"] == MAX_ARCHIVE_LIMIT

    def test_a_supplied_zero_is_not_treated_as_absent(self) -> None:
        """`limit or DEFAULT` silently turned 0 into a full page, so a caller that
        asked for nothing received fifty rows. Absent takes the default; 0 is an
        out-of-range request and says so."""
        with pytest.raises(ValueError, match="limit must be"):
            read_archive(
                {"tenantId": "t-1", "limit": 0},
                cold_store=FakeColdStore(),
                projection=PROJECTION,
                scope_key="modelId",
            )

    def test_an_absent_limit_still_takes_the_default(self) -> None:
        """The other half of the distinction — fixing zero must not break absence."""
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1", "limit": None},
            cold_store=store,
            projection=PROJECTION,
            scope_key="modelId",
        )
        assert store.calls[0]["limit"] == DEFAULT_ARCHIVE_LIMIT


class TestPartitionPruning:
    def test_a_time_bound_also_bounds_the_partition(self) -> None:
        """The difference between scanning a window and scanning the table."""
        at_least, at_most = archive_partition_bounds(
            PROJECTION, since="2026-08-01T00:00:00.000+00:00", granularity="day"
        )
        assert at_least["started_date"] == "2026-08-01"
        assert at_least["started_at"] == "2026-08-01T00:00:00.000+00:00"
        assert at_most == {}

    def test_the_timestamp_predicate_is_kept_as_well(self) -> None:
        """A partition is coarser than the requested window, so the partition bound
        alone would return rows just outside it."""
        at_least, at_most = archive_partition_bounds(
            PROJECTION,
            since="2026-08-01T06:00:00.000+00:00",
            until="2026-08-01T18:00:00.000+00:00",
            granularity="day",
        )
        assert at_least["started_date"] == at_most["started_date"] == "2026-08-01"
        assert at_least["started_at"] != at_most["started_at"]

    def test_granularity_is_respected(self) -> None:
        at_least, _ = archive_partition_bounds(
            PROJECTION, since="2026-08-29T14:00:00.000+00:00", granularity="hour"
        )
        assert at_least["started_date"] == "2026-08-29T14"

    def test_no_bounds_means_no_predicates(self) -> None:
        assert archive_partition_bounds(PROJECTION) == ({}, {})

    def test_the_bounds_reach_the_query(self) -> None:
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1", "since": "2026-08-01T00:00:00.000+00:00"},
            cold_store=store,
            projection=PROJECTION,
            scope_key="modelId",
        )
        assert store.calls[0]["at_least"]["started_date"] == "2026-08-01"


class TestOrderingAndShape:
    def test_it_reads_newest_first(self) -> None:
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1"}, cold_store=store, projection=PROJECTION, scope_key="modelId"
        )
        assert store.calls[0]["order_by"] == "started_at"
        assert store.calls[0]["descending"] is True

    def test_it_reports_the_tier_it_answered_from(self) -> None:
        """The caller passes this straight through; deriving it in two places is how
        the two come to disagree."""
        result = read_archive(
            {"tenantId": "t-1"},
            cold_store=FakeColdStore(),
            projection=PROJECTION,
            scope_key="modelId",
        )
        assert result["searchedTier"] == "archive"

    def test_it_returns_no_cursor(self) -> None:
        """Athena has no stable resume token, and emulating one with OFFSET re-scans
        everything before it. Saying so beats a cursor that costs a full re-scan."""
        result = read_archive(
            {"tenantId": "t-1"},
            cold_store=FakeColdStore(),
            projection=PROJECTION,
            scope_key="modelId",
        )
        assert result["nextCursor"] is None

    def test_the_projection_omits_caller_context(self) -> None:
        """A list view does not show it, and a narrower projection is a cheaper scan."""
        assert "caller_context" not in ARCHIVE_LIST_COLUMNS

    def test_the_projection_keeps_what_a_row_renders(self) -> None:
        """Cost and attributes are what the grid shows per row (price; model, kind,
        provider). Without them an archived row renders blank beside a live one."""
        assert {"cost", "attributes", "usage"} <= set(ARCHIVE_LIST_COLUMNS)

    def test_every_projected_column_is_declared(self) -> None:
        assert set(ARCHIVE_LIST_COLUMNS) <= set(PROJECTION.column_types)


class TestCellParsing:
    def test_json_columns_come_back_as_values(self) -> None:
        """Athena returns every cell as text; a caller receiving '{"a":1}' as a string
        would have to parse it at every call site."""
        item = archive_row_to_item(_row(), scope_key="modelId")
        assert item["usage"] == {"input_tokens": 100}

    def test_numerics_come_back_as_numbers(self) -> None:
        assert archive_row_to_item(_row(), scope_key="modelId")["durationMs"] == 1000

    def test_a_malformed_json_cell_does_not_lose_the_row(self) -> None:
        """The row's identity and outcome are still worth returning; one bad usage
        value should not hide an invocation from an operator looking for it."""
        seen: list[str] = []
        item = archive_row_to_item(
            _row(usage="{not json"), scope_key="modelId", on_json_error=seen.append
        )
        assert item["usage"] is None
        assert item["invocationId"] == "inv-1"
        assert seen, "the caller should be told, not silently given None"

    def test_an_unparseable_number_does_not_lose_the_row(self) -> None:
        item = archive_row_to_item(_row(duration_ms="abc"), scope_key="modelId")
        assert item["durationMs"] is None
        assert item["invocationId"] == "inv-1"

    def test_an_absent_number_is_none_not_zero(self) -> None:
        """Absent is not zero: a run that reported no duration is not instantaneous."""
        assert (
            archive_row_to_item(_row(duration_ms=None), scope_key="modelId")["durationMs"] is None
        )

    def test_the_log_pointer_is_rebuilt_only_when_complete(self) -> None:
        """A bucket without a key points at nothing, so offering it as a log reference
        would give the UI a link that always fails."""
        assert "logRef" not in archive_row_to_item(_row(log_ref_bucket="b"), scope_key="modelId")
        item = archive_row_to_item(
            _row(log_ref_bucket="b", log_ref_key="k", log_ref_size_bytes="12"),
            scope_key="modelId",
        )
        assert item["logRef"] == {"bucket": "b", "key": "k", "sizeBytes": 12}


class TestItIsDomainAgnostic:
    """A second domain supplies only data."""

    def test_the_scope_is_named_by_the_domain(self) -> None:
        """The cold column is always scope_id so one cross-domain template can read
        every export; each API names it for what it actually scopes."""
        models = archive_row_to_item(_row(), scope_key="modelId")
        agents = archive_row_to_item(_row(), scope_key="agentId")
        assert models["modelId"] == agents["agentId"] == "scope-1"
        assert "agentId" not in models
        assert "modelId" not in agents

    def test_the_scope_filter_follows_the_same_naming(self) -> None:
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1", "agentId": "a-9"},
            cold_store=store,
            projection=PROJECTION,
            scope_key="agentId",
        )
        assert store.calls[0]["equals"]["scope_id"] == "a-9"

    def test_the_other_domains_scope_key_is_ignored(self) -> None:
        """So an agents query carrying a stray modelId does not silently filter on it."""
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1", "modelId": "m-1"},
            cold_store=store,
            projection=PROJECTION,
            scope_key="agentId",
        )
        assert "scope_id" not in store.calls[0]["equals"]

    def test_a_status_filter_works_for_either(self) -> None:
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1", "status": "FAILED"},
            cold_store=store,
            projection=PROJECTION,
            scope_key="agentId",
        )
        assert store.calls[0]["equals"]["status"] == "FAILED"

    def test_a_domain_can_narrow_the_projection(self) -> None:
        store = FakeColdStore()
        read_archive(
            {"tenantId": "t-1"},
            cold_store=store,
            projection=PROJECTION,
            scope_key="agentId",
            columns=("tenant_id", "invocation_id", "status"),
        )
        assert store.calls[0]["columns"] == ("tenant_id", "invocation_id", "status")


class TestConformedView:
    """Both deeper tiers read through one shape, whichever spelling they return."""

    def test_index_document_and_archive_item_read_the_same(self) -> None:
        from shared_utilities.invocation_cold import conformed_view

        document = {
            "invocation_id": "i-1",
            "scope_id": "m-1",
            "status": "SUCCEEDED",
            "started_at": "2026-10-14T10:00:00.000+00:00",
            "completed_at": "2026-10-14T10:00:01.000+00:00",
            "duration_ms": 1000,
            "source_service": "svc",
            "usage": {"input_tokens": 5},
            "cost": {"total_cost": "0.001", "currency": "USD", "status": "PRICED"},
            "attributes": {"provider": "bedrock"},
        }
        archive = archive_row_to_item(
            {
                "invocation_id": "i-1",
                "scope_id": "m-1",
                "status": "SUCCEEDED",
                "started_at": "2026-10-14T10:00:00.000+00:00",
                "completed_at": "2026-10-14T10:00:01.000+00:00",
                "duration_ms": "1000",
                "source_service": "svc",
                "usage": '{"input_tokens": 5}',
                "cost": '{"total_cost": "0.001", "currency": "USD", "status": "PRICED"}',
                "attributes": '{"provider": "bedrock"}',
            },
            scope_key="modelId",
        )
        from_index = conformed_view(document, scope_key="modelId")
        from_archive = conformed_view(archive, scope_key="modelId")
        for key in ("invocation_id", "scope_id", "duration_ms", "usage", "cost", "attributes"):
            assert from_index[key] == from_archive[key], key
        assert from_archive["cost"]["total_cost"] == "0.001"
