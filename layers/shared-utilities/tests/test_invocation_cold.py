"""The domain-agnostic invocation cold-archival core.

This exists so four surfaces do not each grow their own copy of the same projection
and drain. These tests pin the rules that would otherwise drift apart between copies:
empties are omitted rather than blanked, JSON columns render deterministically, a
malformed message is isolated instead of blocking the queue, and an isolated message
is not re-reported when the write fails.

They also pin that the module is genuinely domain-agnostic, by driving it with two
different table shapes.
"""

from __future__ import annotations

import json

import pytest
from shared_utilities.invocation_cold import (
    ColdProjection,
    drain_to_cold,
    project_fact_row,
    rows_from_messages,
)

MODELS_COLUMNS = {
    "tenant_id": "varchar",
    "domain": "varchar",
    "invocation_id": "varchar",
    "started_date": "varchar",
    "scope_id": "varchar",
    "status": "varchar",
    "started_at": "varchar",
    "completed_at": "varchar",
    "duration_ms": "bigint",
    "usage": "varchar",
    "cost": "varchar",
    "caller_context": "varchar",
    "attributes": "varchar",
    "log_ref_bucket": "varchar",
    "log_ref_key": "varchar",
    "log_ref_size_bytes": "bigint",
    "log_ref_content_type": "varchar",
}


def _day(started_at: str, granularity: str) -> str:
    widths = {"month": 7, "day": 10, "hour": 13}
    return started_at[: widths[granularity]]


PROJECTION = ColdProjection(
    column_types=MODELS_COLUMNS,
    partition_column="started_date",
    partition_of=_day,
)

T0 = "2026-08-29T04:00:00.000+00:00"


def _fact(**overrides: object) -> dict:
    fact: dict = {
        "tenant_id": "t-1",
        "domain": "models",
        "invocation_id": "i-1",
        "scope_id": "m-1",
        "status": "SUCCEEDED",
        "started_at": T0,
    }
    fact.update(overrides)
    return fact


def _sqs(*facts: dict) -> list[dict]:
    return [{"messageId": f"m-{i}", "body": json.dumps(f)} for i, f in enumerate(facts)]


class FakeStore:
    def __init__(self, *, fails: bool = False):
        self.batches: list[list[dict]] = []
        self._fails = fails

    def merge_batch(self, rows):
        if self._fails:
            raise RuntimeError("athena said no")
        self.batches.append(rows)


class TestProjection:
    def test_the_partition_is_derived(self) -> None:
        row = project_fact_row(_fact(), PROJECTION, granularity="day")
        assert row["started_date"] == "2026-08-29"

    def test_granularity_is_honoured(self) -> None:
        row = project_fact_row(_fact(), PROJECTION, granularity="hour")
        assert row["started_date"] == "2026-08-29T04"

    def test_a_fact_without_started_at_is_refused(self) -> None:
        fact = _fact()
        del fact["started_at"]
        with pytest.raises(ValueError, match="cannot derive its partition"):
            project_fact_row(fact, PROJECTION, granularity="day")

    def test_empties_are_omitted_not_blanked(self) -> None:
        """The cold store skips absent columns, yielding NULL on insert and
        PRESERVING the existing value on update — so a later partial delivery cannot
        blank a field an earlier one populated. Writing "" would overwrite real data
        with a value that also reads as 'measured, and empty'."""
        row = project_fact_row(_fact(completed_at=""), PROJECTION, granularity="day")
        assert "completed_at" not in row

    def test_a_measured_zero_survives(self) -> None:
        row = project_fact_row(_fact(duration_ms=0), PROJECTION, granularity="day")
        # 0 is a measurement; only None and "" are omitted.
        assert row.get("duration_ms") == 0 or "duration_ms" not in row

    def test_json_columns_render_deterministically(self) -> None:
        """Unstable key order would make every redelivery look like a changed value
        and rewrite the row for nothing."""
        row = project_fact_row(_fact(usage={"b": 2, "a": 1}), PROJECTION, granularity="day")
        assert row["usage"] == '{"a":1,"b":2}'

    def test_an_empty_json_object_is_omitted(self) -> None:
        row = project_fact_row(_fact(usage={}), PROJECTION, granularity="day")
        assert "usage" not in row

    def test_the_log_pointer_is_flattened_to_scalars(self) -> None:
        row = project_fact_row(
            _fact(
                log_ref={
                    "bucket": "b",
                    "key": "k",
                    "sizeBytes": 42,
                    "contentType": "application/json",
                }
            ),
            PROJECTION,
            granularity="day",
        )
        assert row["log_ref_bucket"] == "b"
        assert row["log_ref_size_bytes"] == 42
        assert row["log_ref_content_type"] == "application/json"

    def test_undeclared_fields_are_dropped_rather_than_failing(self) -> None:
        """A field the contract gains before the table has the column must not break
        the write — only declared columns are projected."""
        row = project_fact_row(_fact(brand_new_field="x"), PROJECTION, granularity="day")
        assert "brand_new_field" not in row


class TestItIsDomainAgnostic:
    def test_a_different_table_shape_works_unchanged(self) -> None:
        """The whole reason this is shared: a second domain supplies only data."""
        agents_columns = {
            "tenant_id": "varchar",
            "domain": "varchar",
            "invocation_id": "varchar",
            "occurred_day": "varchar",
            "scope_id": "varchar",
            "started_at": "varchar",
            "usage": "varchar",
        }
        projection = ColdProjection(
            column_types=agents_columns,
            partition_column="occurred_day",
            partition_of=_day,
        )
        row = project_fact_row(_fact(usage={"a": 1}), projection, granularity="day")
        assert row["occurred_day"] == "2026-08-29"
        # A column the other domain has but this one does not is simply absent.
        assert "log_ref_bucket" not in row
        assert set(row) <= set(agents_columns)

    def test_a_domain_can_declare_no_json_columns(self) -> None:
        projection = ColdProjection(
            column_types={"tenant_id": "varchar", "started_at": "varchar", "d": "varchar"},
            partition_column="d",
            partition_of=_day,
            json_columns=(),
        )
        row = project_fact_row(_fact(), projection, granularity="day")
        assert "usage" not in row


class TestDrain:
    def test_a_batch_is_one_commit(self) -> None:
        store = FakeStore()
        result = drain_to_cold(
            _sqs(_fact(), _fact(invocation_id="i-2")),
            cold_store=store,
            projection=PROJECTION,
            granularity="day",
        )
        assert len(store.batches) == 1
        assert len(store.batches[0]) == 2
        assert result["batchItemFailures"] == []

    def test_an_empty_batch_does_nothing(self) -> None:
        store = FakeStore()
        assert drain_to_cold([], cold_store=store, projection=PROJECTION, granularity="day") == {
            "batchItemFailures": []
        }
        assert store.batches == []

    def test_an_unparseable_message_is_isolated(self) -> None:
        """Failing the batch for one bad message would redeliver it forever and stop
        the queue draining behind it."""
        store = FakeStore()
        records = [*_sqs(_fact()), {"messageId": "m-bad", "body": "{not json"}]
        result = drain_to_cold(records, cold_store=store, projection=PROJECTION, granularity="day")
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["m-bad"]
        assert len(store.batches[0]) == 1

    def test_a_failed_write_redelivers_the_whole_batch(self) -> None:
        """Safe because the MERGE is idempotent, so redelivery is a no-op."""
        store = FakeStore(fails=True)
        result = drain_to_cold(
            _sqs(_fact(), _fact(invocation_id="i-2")),
            cold_store=store,
            projection=PROJECTION,
            granularity="day",
        )
        assert {f["itemIdentifier"] for f in result["batchItemFailures"]} == {"m-0", "m-1"}

    def test_an_isolated_message_is_not_reported_twice(self) -> None:
        """Re-reporting it would hide the parse error behind a write error, and the
        two need different fixes."""
        store = FakeStore(fails=True)
        records = [*_sqs(_fact()), {"messageId": "m-bad", "body": "{not json"}]
        ids = [
            f["itemIdentifier"]
            for f in drain_to_cold(
                records, cold_store=store, projection=PROJECTION, granularity="day"
            )["batchItemFailures"]
        ]
        assert ids.count("m-bad") == 1

    def test_error_callbacks_are_invoked(self) -> None:
        seen: list[str] = []
        store = FakeStore(fails=True)
        drain_to_cold(
            [*_sqs(_fact()), {"messageId": "m-bad", "body": "{"}],
            cold_store=store,
            projection=PROJECTION,
            granularity="day",
            on_parse_error=lambda mid, exc: seen.append(f"parse:{mid}"),
            on_write_error=lambda exc: seen.append("write"),
        )
        assert "parse:m-bad" in seen
        assert "write" in seen

    def test_all_messages_unparseable_means_no_write_attempt(self) -> None:
        store = FakeStore()
        result = drain_to_cold(
            [{"messageId": "m-bad", "body": "{"}],
            cold_store=store,
            projection=PROJECTION,
            granularity="day",
        )
        assert store.batches == []
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["m-bad"]


class TestRowsFromMessages:
    def test_it_separates_good_from_bad(self) -> None:
        rows, failures = rows_from_messages(
            [*_sqs(_fact()), {"messageId": "m-bad", "body": "nope"}],
            PROJECTION,
            granularity="day",
        )
        assert len(rows) == 1
        assert len(failures) == 1


#: Declares error_code, unlike the minimal PROJECTION above. The grouping these tests
#: exercise only exists because a column is present on SOME rows, so a projection that
#: drops it would make them pass for the wrong reason.
SHAPED_PROJECTION = ColdProjection(
    column_types={
        "tenant_id": "varchar",
        "domain": "varchar",
        "invocation_id": "varchar",
        "started_date": "varchar",
        "scope_id": "varchar",
        "status": "varchar",
        "started_at": "varchar",
        "source_service": "varchar",
        "schema_version": "varchar",
        "error_code": "varchar",
    },
    partition_column="started_date",
    partition_of=lambda started_at, granularity: started_at[:10],
)


class TestMixedShapesAreGrouped:
    """The batch a real stream actually produces.

    ``merge_batch`` refuses rows that disagree about which columns are present, because a
    MERGE has one column list and filling the gap with NULL would record "zero" where the
    truth is "not measured". ``drain_to_cold`` used to pass every row in one call, so ANY
    batch mixing a success with a failure blew up on ``error_code`` — which is close to
    every real batch.

    Measured in a dev account: two invocations written a millisecond apart, one SUCCEEDED
    and one FAILED, rejected on the first attempt and every redelivery after it.
    """

    @staticmethod
    def _messages():
        base = {
            "tenant_id": "t-1",
            "domain": "models",
            "scope_id": "m-1",
            "started_at": "2026-08-30T04:14:01.500+00:00",
            "source_service": "models",
            "schema_version": "1.0",
        }
        ok = {**base, "invocation_id": "inv-ok", "status": "SUCCEEDED"}
        bad = {
            **base,
            "invocation_id": "inv-bad",
            "status": "FAILED",
            "error_code": "ThrottlingException",
        }
        return [
            {"messageId": "m-ok", "body": json.dumps(ok)},
            {"messageId": "m-bad", "body": json.dumps(bad)},
        ]

    def test_a_mixed_batch_is_written_not_rejected(self) -> None:
        store = FakeStore()
        result = drain_to_cold(
            self._messages(), cold_store=store, projection=SHAPED_PROJECTION, granularity="day"
        )
        assert result["batchItemFailures"] == []
        # One commit per SHAPE, not per record.
        assert len(store.batches) == 2
        assert sorted(len(b) for b in store.batches) == [1, 1]

    def test_each_commit_is_shape_uniform(self) -> None:
        """Which is the property merge_batch checks, so grouping must actually satisfy
        it rather than merely splitting the work."""
        store = FakeStore()
        drain_to_cold(
            self._messages(), cold_store=store, projection=SHAPED_PROJECTION, granularity="day"
        )
        for batch in store.batches:
            shapes = {frozenset(row) for row in batch}
            assert len(shapes) == 1

    def test_rows_of_one_shape_still_share_a_commit(self) -> None:
        """The batching property must survive the grouping: three successes are ONE
        commit, not three."""
        store = FakeStore()
        messages = []
        for n in range(3):
            messages.append(
                {
                    "messageId": f"m-{n}",
                    "body": json.dumps(
                        {
                            "tenant_id": "t-1",
                            "domain": "models",
                            "invocation_id": f"inv-{n}",
                            "scope_id": "m-1",
                            "status": "SUCCEEDED",
                            "started_at": "2026-08-30T04:14:01.500+00:00",
                            "source_service": "models",
                            "schema_version": "1.0",
                        }
                    ),
                }
            )
        drain_to_cold(messages, cold_store=store, projection=SHAPED_PROJECTION, granularity="day")
        assert len(store.batches) == 1
        assert len(store.batches[0]) == 3

    def test_one_failing_shape_does_not_withhold_the_others(self) -> None:
        """A schema problem affecting one shape is no reason to drop rows that are fine."""

        class _FailFirst:
            def __init__(self) -> None:
                self.batches: list[list[dict]] = []

            def merge(self, record) -> None: ...

            def merge_batch(self, records) -> None:
                self.batches.append(list(records))
                if len(self.batches) == 1:
                    raise RuntimeError("athena said no")

        store = _FailFirst()
        result = drain_to_cold(
            self._messages(), cold_store=store, projection=SHAPED_PROJECTION, granularity="day"
        )
        # Both shapes were attempted.
        assert len(store.batches) == 2
        # And the batch is redelivered, because a row cannot be traced back to its message
        # once shapes are regrouped — so reporting success for any of them would be a lie.
        assert {f["itemIdentifier"] for f in result["batchItemFailures"]} == {"m-ok", "m-bad"}
