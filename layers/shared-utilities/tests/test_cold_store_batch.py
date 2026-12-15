"""Batched cold-tier writes and the retention delete.

The batch path exists because one MERGE per record is one Iceberg commit and one
snapshot per record: Iceberg degrades under many tiny commits, snapshot management
has more to expire than it needs to, and concurrent single-row commits produce the
commit conflicts this platform has already had to handle.

These tests pin the properties that make the batch safe rather than merely
convenient: it de-duplicates (Athena REJECTS a MERGE whose source matches a target
row twice), it refuses a mixed-shape batch (writing NULL for a column a row did not
measure records "zero" where the truth is "not measured"), and it still renders
every value as a validated inline literal rather than through ExecutionParameters.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from shared_utilities.cold_store import MAX_STATEMENT_BYTES, AthenaIcebergColdStore, ColdStoreError

COLUMNS = {
    "tenant_id": "varchar",
    "invocation_id": "varchar",
    "status": "varchar",
    "amount": "decimal(38,12)",
}
KEYS = ("tenant_id", "invocation_id")


class FakeAthena:
    def __init__(self, *, state: str = "SUCCEEDED"):
        self.queries: list[str] = []
        self.results: dict = {"ResultSet": {"Rows": []}}
        self._state = state

    def start_query_execution(self, *, QueryString, WorkGroup):  # noqa: N803
        self.queries.append(QueryString)
        return {"QueryExecutionId": f"q-{len(self.queries)}"}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        return {
            "QueryExecution": {"Status": {"State": self._state, "StateChangeReason": "because"}}
        }

    def get_query_results(self, *, QueryExecutionId):  # noqa: N803
        return self.results


def _store(client: FakeAthena | None = None) -> AthenaIcebergColdStore:
    return AthenaIcebergColdStore(
        database="models_invocations",
        table="invocations",
        workgroup="wg",
        column_types=COLUMNS,
        key_columns=KEYS,
        catalog="s3tablescatalog/medialake-dev-cold",
        athena_client=client or FakeAthena(),
        poll_interval_s=0,
    )


def _row(inv: str, **overrides: object) -> dict:
    row: dict = {
        "tenant_id": "t-1",
        "invocation_id": inv,
        "status": "SUCCEEDED",
        "amount": Decimal("0.001"),
    }
    row.update(overrides)
    return row


class TestOneCommitPerBatch:
    def test_a_batch_is_a_single_query(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1"), _row("i-2"), _row("i-3")])
        assert len(client.queries) == 1

    def test_every_row_appears_in_the_values_list(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1"), _row("i-2")])
        sql = client.queries[0]
        assert "'i-1'" in sql
        assert "'i-2'" in sql
        assert "VALUES" in sql

    def test_an_empty_batch_issues_no_query(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([])
        assert client.queries == []

    def test_the_merge_predicate_is_the_natural_key(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1")])
        sql = client.queries[0]
        assert 't."tenant_id" = s."tenant_id"' in sql
        assert 't."invocation_id" = s."invocation_id"' in sql

    def test_key_columns_are_not_in_the_update_set(self) -> None:
        """Updating a key to itself is noise, and Trino rejects assigning to a
        column used in the ON predicate in some engines — so it is excluded."""
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1")])
        update_clause = client.queries[0].split("WHEN MATCHED THEN UPDATE SET")[1]
        assert '"status"' in update_clause
        assert '"tenant_id"' not in update_clause.split("WHEN NOT MATCHED")[0]

    def test_a_failed_query_raises(self) -> None:
        client = FakeAthena(state="FAILED")
        with pytest.raises(ColdStoreError, match="ended FAILED"):
            _store(client).merge_batch([_row("i-1")])


class TestStatementLimit:
    """Athena refuses a QueryString over 262,144 characters before running it, so
    a batch that renders past the limit must be split, not sent."""

    def test_an_oversized_batch_is_split_into_merges_that_each_fit(self) -> None:
        client = FakeAthena()
        rows = [_row(f"i-{n}", status="x" * 2_000) for n in range(400)]
        _store(client).merge_batch(rows)
        assert len(client.queries) > 1
        assert all(len(q.encode("utf-8")) <= MAX_STATEMENT_BYTES for q in client.queries)
        written = "".join(client.queries)
        assert all(f"'i-{n}'" in written for n in range(400))

    def test_a_batch_that_fits_stays_one_merge(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row(f"i-{n}") for n in range(400)])
        assert len(client.queries) == 1

    def test_one_row_over_the_limit_is_refused_unsent(self) -> None:
        client = FakeAthena()
        with pytest.raises(ValueError, match="statement limit"):
            _store(client).merge_batch([_row("i-1", status="x" * MAX_STATEMENT_BYTES)])
        assert client.queries == []


class TestDeduplication:
    """Athena REJECTS a MERGE whose source matches a target row twice, and
    at-least-once delivery makes a duplicated key routine."""

    def test_a_repeated_key_collapses_to_one_row(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1"), _row("i-1")])
        # One VALUES tuple, not two.
        assert client.queries[0].count("'i-1'") == 1

    def test_the_last_occurrence_wins(self) -> None:
        """A later delivery of the same key is the fresher state."""
        client = FakeAthena()
        _store(client).merge_batch(
            [_row("i-1", status="IN_PROGRESS"), _row("i-1", status="SUCCEEDED")]
        )
        sql = client.queries[0]
        assert "'SUCCEEDED'" in sql
        assert "'IN_PROGRESS'" not in sql

    def test_distinct_keys_are_all_kept(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1"), _row("i-2"), _row("i-1")])
        sql = client.queries[0]
        assert sql.count("'i-1'") == 1
        assert sql.count("'i-2'") == 1


class TestKeyColumnsMustBind:
    @pytest.mark.parametrize("bad", [None, ""])
    def test_an_empty_key_is_refused(self, bad: object) -> None:
        """A NULL in a MERGE predicate matches nothing, so the statement would
        APPEND a fresh row on every redelivery instead of updating in place."""
        with pytest.raises(ValueError, match="must be non-empty"):
            _store().merge_batch([_row("i-1", invocation_id=bad)])

    def test_a_missing_key_column_is_refused(self) -> None:
        row = _row("i-1")
        del row["tenant_id"]
        with pytest.raises(ValueError, match="must be non-empty"):
            _store().merge_batch([row])


class TestMixedShapeBatchIsRefused:
    def test_rows_disagreeing_about_columns_are_refused(self) -> None:
        """Writing NULL for a column a row did not measure records "zero" where
        the truth is "not measured" — the confusion the contract prevents."""
        with pytest.raises(ValueError, match="same columns"):
            _store().merge_batch([_row("i-1"), _row("i-2", amount=None)])

    def test_the_error_names_the_differing_columns(self) -> None:
        with pytest.raises(ValueError, match="amount"):
            _store().merge_batch([_row("i-1"), _row("i-2", amount=None)])

    def test_a_uniformly_narrower_batch_is_fine(self) -> None:
        """Consistently omitting a column is not a mixed shape — it just means
        the batch does not write that column, leaving it NULL on insert."""
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1", amount=None), _row("i-2", amount=None)])
        assert len(client.queries) == 1
        assert "amount" not in client.queries[0]


class TestValuesAreLiteralsNotParameters:
    """An Athena ``?`` is not a bound value: the parameter text is substituted and
    evaluated as a SQL expression. See sql_string_literal's measured proof."""

    def test_no_execution_parameters_are_used(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1")])
        assert "?" not in client.queries[0]

    def test_a_quote_in_a_value_is_doubled(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1", status="O'Brien")])
        assert "'O''Brien'" in client.queries[0]

    def test_a_decimal_renders_without_scientific_notation(self) -> None:
        """str(Decimal("1E-12")) is "1E-12", which Trino rejects casting to
        decimal — and a per-token cost is routinely that small."""
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1", amount=Decimal("1E-12"))])
        assert "0.000000000001" in client.queries[0]

    def test_control_characters_are_refused(self) -> None:
        with pytest.raises(ValueError, match="control characters"):
            _store().merge_batch([_row("i-1", status="a\x01b")])

    def test_types_are_cast_on_the_first_row_only(self) -> None:
        """Trino takes a VALUES list's column types from its first row and
        requires the rest to be assignment-compatible, so repeating the casts is
        redundant text — and statement size bounds the batch."""
        client = FakeAthena()
        _store(client).merge_batch([_row("i-1"), _row("i-2"), _row("i-3")])
        assert client.queries[0].count("CAST(") == len(COLUMNS)


class TestSelect:
    """Archive reads live here because this class already owns the only validated
    path from a Python value to cold-tier SQL."""

    def _client(self, rows: list[list[str | None]]) -> FakeAthena:
        client = FakeAthena()
        header = {"Data": [{"VarCharValue": "h"}]}
        client.results = {  # type: ignore[attr-defined]
            "ResultSet": {
                "Rows": [header]
                + [
                    {"Data": [({"VarCharValue": v} if v is not None else {}) for v in row]}
                    for row in rows
                ]
            }
        }
        return client

    def test_it_projects_and_filters(self) -> None:
        client = self._client([["t-1", "i-1"]])
        rows = _store(client).select(
            columns=("tenant_id", "invocation_id"),
            equals={"tenant_id": "t-1"},
            order_by="invocation_id",
            limit=10,
        )
        sql = client.queries[0]
        assert sql.startswith("SELECT")
        assert "\"tenant_id\" = 't-1'" in sql
        assert 'ORDER BY "invocation_id" DESC' in sql
        assert "LIMIT 10" in sql
        assert rows == [{"tenant_id": "t-1", "invocation_id": "i-1"}]

    def test_range_bounds_are_inclusive_and_anded(self) -> None:
        client = self._client([])
        _store(client).select(
            columns=("tenant_id",),
            at_least={"status": "a"},
            at_most={"status": "z"},
        )
        sql = client.queries[0]
        assert "\"status\" >= 'a'" in sql
        assert "\"status\" <= 'z'" in sql
        assert " AND " in sql

    def test_an_undeclared_projection_column_is_refused(self) -> None:
        """Syntactically fine but not a column of this table can only be a mistake
        or an injection attempt; both are better refused than sent to Athena."""
        with pytest.raises(ValueError, match="not a declared column"):
            _store().select(columns=("tenant_id", "secret"))

    def test_an_undeclared_filter_column_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a declared column"):
            _store().select(columns=("tenant_id",), equals={"whatever": "x"})

    def test_an_injected_column_name_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a declared column"):
            _store().select(columns=('tenant_id" , "1',))

    def test_an_injected_value_is_neutralised(self) -> None:
        client = self._client([])
        _store(client).select(columns=("tenant_id",), equals={"tenant_id": "x' OR '1'='1"})
        assert "'x'' OR ''1''=''1'" in client.queries[0]

    def test_ascending_is_available(self) -> None:
        client = self._client([])
        _store(client).select(columns=("tenant_id",), order_by="status", descending=False)
        assert 'ORDER BY "status" ASC' in client.queries[0]

    def test_no_columns_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at least one column"):
            _store().select(columns=())

    def test_a_zero_limit_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at least 1"):
            _store().select(columns=("tenant_id",), limit=0)

    def test_a_short_data_row_does_not_shift_columns(self) -> None:
        """Athena omits trailing nulls in some shapes; reading positionally by index
        would move every remaining value into the wrong column."""
        client = self._client([["t-1", None]])
        rows = _store(client).select(columns=("tenant_id", "invocation_id"))
        assert rows == [{"tenant_id": "t-1", "invocation_id": None}]

    def test_a_failed_read_raises(self) -> None:
        client = FakeAthena(state="FAILED")
        with pytest.raises(ColdStoreError, match="ended FAILED"):
            _store(client).select(columns=("tenant_id",))


class TestRetentionDelete:
    def test_it_deletes_below_the_bound(self) -> None:
        client = FakeAthena()
        _store(client).delete_before(column="status", value="2026-01-01")
        sql = client.queries[0]
        assert sql.startswith("DELETE FROM")
        assert "\"status\" < '2026-01-01'" in sql

    def test_it_targets_the_qualified_table(self) -> None:
        client = FakeAthena()
        _store(client).delete_before(column="status", value="x")
        assert (
            '"s3tablescatalog/medialake-dev-cold"."models_invocations"."invocations"'
            in (client.queries[0])
        )

    def test_an_undeclared_column_is_refused(self) -> None:
        """The column is interpolated because SQL cannot parameterise an
        identifier, so it must be one we already know."""
        with pytest.raises(ValueError, match="not a declared column"):
            _store().delete_before(column="whatever", value="x")

    def test_an_injected_column_name_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a declared column"):
            _store().delete_before(column='status" OR "1"="1', value="x")

    def test_an_injected_value_is_neutralised(self) -> None:
        client = FakeAthena()
        _store(client).delete_before(column="status", value="x' OR '1'='1")
        assert "'x'' OR ''1''=''1'" in client.queries[0]

    def test_a_failed_delete_raises(self) -> None:
        client = FakeAthena(state="FAILED")
        with pytest.raises(ColdStoreError):
            _store(client).delete_before(column="status", value="x")


class TestTheProtocolSplit:
    """Two protocols, because two kinds of consumer depend on different things.

    TTL-expiry archivers go through ``shared_utilities.archival``, which calls ``merge``
    and nothing else. Stream writers depend on ``merge_batch`` — and specifically on its
    one-commit-per-batch property, not merely on the rows landing, because one commit
    per record is what makes Iceberg accumulate snapshots and conflict under
    concurrency.
    """

    def test_a_single_record_writer_satisfies_the_narrow_protocol(self) -> None:
        from shared_utilities.cold_store import ColdRecordWriter

        class OnlyMerge:
            def merge(self, record) -> None: ...

        assert isinstance(OnlyMerge(), ColdRecordWriter)

    def test_it_does_not_satisfy_the_batch_protocol(self) -> None:
        """The distinction has to be real, or splitting them bought nothing."""
        from shared_utilities.cold_store import ColdStore

        class OnlyMerge:
            def merge(self, record) -> None: ...

        assert not isinstance(OnlyMerge(), ColdStore)

    def test_a_batch_writer_satisfies_both(self) -> None:
        from shared_utilities.cold_store import ColdRecordWriter, ColdStore

        class Both:
            def merge(self, record) -> None: ...
            def merge_batch(self, records) -> None: ...

        assert isinstance(Both(), ColdStore)
        assert isinstance(Both(), ColdRecordWriter)

    def test_the_real_adapter_satisfies_both(self) -> None:
        """The point of the protocols: the double and the adapter are the same shape."""
        from shared_utilities.cold_store import (
            AthenaIcebergColdStore,
            ColdRecordWriter,
            ColdStore,
        )

        assert issubclass(AthenaIcebergColdStore, ColdStore) or hasattr(
            AthenaIcebergColdStore, "merge_batch"
        )
        assert hasattr(AthenaIcebergColdStore, "merge")
        assert ColdRecordWriter is not ColdStore


class TestEqualityDelete:
    """``delete_where``: a tenant's rows, for the audit service's erase mode."""

    def test_it_deletes_the_matching_rows(self) -> None:
        client = FakeAthena()
        _store(client).delete_where(column="tenant_id", value="t-1")
        assert client.queries[0].startswith("DELETE FROM")
        assert "\"tenant_id\" = 't-1'" in client.queries[0]

    def test_an_undeclared_column_is_refused(self) -> None:
        with pytest.raises(ValueError):
            _store().delete_where(column="whatever", value="x")

    def test_kept_values_are_spared(self) -> None:
        client = FakeAthena()
        _store(client).delete_where(column="tenant_id", value="t-1", keep=("status", ("A", "B'C")))
        assert client.queries[0].endswith("AND \"status\" NOT IN ('A', 'B''C')")

    def test_an_undeclared_keep_column_is_refused(self) -> None:
        with pytest.raises(ValueError):
            _store().delete_where(column="tenant_id", value="x", keep=("nope", ("a",)))

    def test_the_value_is_a_quoted_literal(self) -> None:
        client = FakeAthena()
        _store(client).delete_where(column="tenant_id", value="x' OR '1'='1")
        assert "'x'' OR ''1''=''1'" in client.queries[0]


class TestAStatementNeverExceedsAthenasLimit:
    """Athena rejects a query string over 262,144 characters, and the rejection fails
    every row in it. A 1000-message audit batch crossed the limit and every message
    went to the DLQ."""

    LIMIT = 262_144

    def _rows(self, n: int, size: int) -> list[dict]:
        return [
            {"tenant_id": "t", "invocation_id": f"i-{k}", "status": "x" * size} for k in range(n)
        ]

    def test_a_large_batch_is_split_into_statements_under_the_limit(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch(self._rows(1000, 1000))
        assert len(client.queries) > 1
        assert all(len(q) < self.LIMIT for q in client.queries)

    def test_every_row_is_written_exactly_once(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch(self._rows(1000, 1000))
        for k in range(1000):
            assert sum(f"'i-{k}'" in q for q in client.queries) == 1

    def test_a_small_batch_is_still_one_statement(self) -> None:
        client = FakeAthena()
        _store(client).merge_batch(self._rows(10, 100))
        assert len(client.queries) == 1
