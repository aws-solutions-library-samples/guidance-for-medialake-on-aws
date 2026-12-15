"""Tests for the cold-tier Iceberg adapter.

The properties that matter: re-delivery cannot duplicate a row, a failed write
raises (so the archival sequence never deletes the warm copy), and no caller
input reaches the SQL text unvalidated.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from shared_utilities import cold_store
from shared_utilities.cold_store import (
    AthenaIcebergColdStore,
    ColdStore,
    ColdStoreError,
    sql_string_literal,
)

COLUMNS = {
    "tenant_id": "varchar",
    "fact_id": "varchar",
    # varchar, matching every cold mapping in the platform. This fixture used to
    # declare "timestamp", which no real mapping does and which the store now
    # refuses: the MERGE renders values as CAST(<literal> AS type) from a string, and
    # Trino's CAST(VARCHAR AS TIMESTAMP) rejects both the "T" separator and the
    # "+00:00" offset that every timestamp here carries. The fixture asserting a
    # schema production does not use is why that looked safe.
    "occurred_at": "varchar",
    "dimension": "varchar",
    "amount": "decimal(38,12)",
    "count": "bigint",
}
KEYS = ("tenant_id", "fact_id")

RECORD = {
    "tenant_id": "t-1",
    "fact_id": "abc123",
    "occurred_at": "2026-08-11T12:00:00Z",
    "dimension": "model_tokens",
    "amount": Decimal("0.065367000000"),
    "count": 5,
}


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    monkeypatch.setattr("shared_utilities.cold_store.time.sleep", lambda _s: None)


class FakeAthena:
    """Records queries and reports a configurable terminal state."""

    def __init__(self, state: str = "SUCCEEDED", reason: str = "", states: list[str] | None = None):
        self.queries: list[tuple[str, str]] = []
        self._state = state
        self._reason = reason
        self._states = states
        self.get_calls = 0

    def start_query_execution(self, *, QueryString, WorkGroup):  # noqa: N803
        # Deliberately NO ExecutionParameters argument: the acceptance for the
        # literal-rendering change is that no cold-tier write depends on it —
        # a store that still passed it would TypeError right here.
        self.queries.append((QueryString, WorkGroup))
        return {"QueryExecutionId": f"q-{len(self.queries)}"}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        self.get_calls += 1
        if self._states:
            state = self._states.pop(0) if len(self._states) > 1 else self._states[0]
        else:
            state = self._state
        return {"QueryExecution": {"Status": {"State": state, "StateChangeReason": self._reason}}}


def _store(client, **overrides) -> AthenaIcebergColdStore:
    kwargs = dict(
        database="agents_cost",
        table="cost_facts",
        workgroup="medialake-cold",
        column_types=COLUMNS,
        key_columns=KEYS,
        athena_client=client,
        poll_interval_s=0,
    )
    kwargs.update(overrides)
    return AthenaIcebergColdStore(**kwargs)


class TestSatisfiesTheProtocol:
    def test_is_a_cold_store(self) -> None:
        assert isinstance(_store(FakeAthena()), ColdStore)


class TestIdempotentMerge:
    def test_emits_a_merge_not_an_insert(self) -> None:
        """Streams are at-least-once; an append would double-count money."""
        client = FakeAthena()
        _store(client).merge(RECORD)
        sql = client.queries[0][0]
        assert sql.startswith("MERGE INTO")
        assert "INSERT INTO" not in sql

    def test_predicate_is_the_natural_key(self) -> None:
        client = FakeAthena()
        _store(client).merge(RECORD)
        sql = client.queries[0][0]
        assert 'ON t."tenant_id" = s."tenant_id" AND t."fact_id" = s."fact_id"' in sql

    def test_matched_rows_are_updated_not_duplicated(self) -> None:
        client = FakeAthena()
        _store(client).merge(RECORD)
        sql = client.queries[0][0]
        assert "WHEN MATCHED THEN UPDATE SET" in sql
        assert "WHEN NOT MATCHED THEN INSERT" in sql

    def test_key_columns_are_not_reassigned_on_update(self) -> None:
        """Updating the predicate columns to themselves is noise at best and an
        Iceberg error at worst."""
        client = FakeAthena()
        _store(client).merge(RECORD)
        update_clause = client.queries[0][0].split("WHEN MATCHED THEN UPDATE SET")[1]
        assert '"tenant_id" =' not in update_clause
        assert '"fact_id" =' not in update_clause

    def test_the_same_record_twice_is_the_same_statement(self) -> None:
        client = FakeAthena()
        store = _store(client)
        store.merge(RECORD)
        store.merge(RECORD)
        assert client.queries[0] == client.queries[1]


class TestValuesAreValidatedLiterals:
    """Values are rendered as validated inline literals, never ExecutionParameters.

    An Athena ``?`` is not a bound value — the parameter text is substituted and
    EVALUATED as a SQL expression (measured: ``2026-07-15`` became ``2004``, and
    ``upper('ab')`` RAN). So the placeholder was never a safety boundary, and the
    money-write path now quotes-and-validates strings instead.
    """

    def test_no_execution_parameters_are_sent(self) -> None:
        client = FakeAthena()
        _store(client).merge(RECORD)
        # FakeAthena would TypeError on ExecutionParameters; also: no ? remains.
        sql, _wg = client.queries[0]
        assert "?" not in sql

    def test_string_values_are_quoted_literals(self) -> None:
        client = FakeAthena()
        _store(client).merge(RECORD)
        sql, _wg = client.queries[0]
        assert "'t-1'" in sql
        assert "'abc123'" in sql
        assert "'model_tokens'" in sql

    def test_a_quote_in_a_value_cannot_break_out(self) -> None:
        client = FakeAthena()
        payload = "'; DROP TABLE cost_facts; --"
        _store(client).merge({**RECORD, "dimension": payload})
        sql, _wg = client.queries[0]
        # The single quote is doubled, so the whole payload stays ONE literal…
        doubled = "'" + payload.replace("'", "''") + "'"
        assert doubled in sql
        # …and removing that literal leaves no trace of the raw payload.
        assert payload not in sql.replace(doubled, "")

    def test_decimal_precision_survives_as_plain_text(self) -> None:
        """Rendering through float is where precision dies."""
        client = FakeAthena()
        _store(client).merge({**RECORD, "amount": Decimal("0.000000000001")})
        assert "0.000000000001" in client.queries[0][0]

    def test_tiny_decimals_are_not_scientific_notation(self) -> None:
        """str(Decimal("1E-12")) is "1E-12", which Trino cannot cast to decimal.
        A per-token cost is routinely that small, so this would fail the cold
        write for most cheap invocations."""
        client = FakeAthena()
        _store(client).merge({**RECORD, "amount": Decimal("1E-12")})
        sql, _wg = client.queries[0]
        assert "1E-12" not in sql
        assert "0.000000000001" in sql

    def test_large_decimals_are_also_plain(self) -> None:
        client = FakeAthena()
        _store(client).merge({**RECORD, "amount": Decimal("1E+6")})
        assert "1000000" in client.queries[0][0]

    @pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
    def test_non_finite_amounts_are_rejected(self, bad: str) -> None:
        """A NaN cost would poison every downstream sum silently."""
        client = FakeAthena()
        with pytest.raises(ValueError, match="non-finite Decimal"):
            _store(client).merge({**RECORD, "amount": Decimal(bad)})

    def test_non_finite_floats_are_rejected_too(self) -> None:
        """Same stance as Decimal: repr(nan)/repr(inf) are bare identifiers to
        Athena, not literals — refuse them with the real cause."""
        from shared_utilities.cold_store import _sql_value

        for bad in (float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError, match="non-finite float"):
                _sql_value(bad)

    def test_types_are_applied_by_cast(self) -> None:
        client = FakeAthena()
        _store(client).merge(RECORD)
        sql, _wg = client.queries[0]
        assert 'CAST(0.065367000000 AS decimal(38,12)) AS "amount"' in sql
        assert 'CAST(5 AS bigint) AS "count"' in sql
        assert "CAST('2026-08-11T12:00:00Z' AS varchar) AS \"occurred_at\"" in sql

    def test_a_control_character_in_a_value_is_refused(self) -> None:
        """The literal renderer validates, it does not merely quote."""
        client = FakeAthena()
        with pytest.raises(ValueError, match="control characters"):
            _store(client).merge({**RECORD, "dimension": "a\nb"})
        assert client.queries == []

    def test_json_text_with_backslashes_is_written_as_data(self) -> None:
        """json.dumps writes \\u2014 for an em dash, \\" for a quote and \\n for a
        newline. Refusing the backslash failed the audit archiver's whole batch on
        one asset title; a Trino literal has no backslash escape, so it is data."""
        client = FakeAthena()
        detail = json.dumps({"title": 'tams1 (live) \u2014 "a"\nb'}, sort_keys=True)
        assert "\\" in detail
        _store(client).merge_batch([{**RECORD, "dimension": detail}])
        sql, _wg = client.queries[0]
        literal = "'" + detail.replace("'", "''") + "'"
        assert f"CAST({literal} AS varchar)" in sql

    def test_a_control_character_in_a_batch_value_is_still_refused(self) -> None:
        client = FakeAthena()
        with pytest.raises(ValueError, match="control characters"):
            _store(client).merge_batch([{**RECORD, "dimension": "a\\b\nc"}])
        assert client.queries == []

    def test_none_is_omitted_never_rendered_as_the_string_null(self) -> None:
        """This test previously asserted the opposite, and the opposite was a bug.

        Writing the four characters N-U-L-L into the column would make every
        downstream ``IS NULL`` check miss it. The column is omitted instead.
        """
        client = FakeAthena()
        _store(client).merge({**RECORD, "count": None})
        sql, _wg = client.queries[0]
        assert "'NULL'" not in sql
        assert '"count"' not in sql


class TestOnlyDeclaredColumnsAreWritten:
    def test_undeclared_fields_are_ignored(self) -> None:
        """A caller adding a field must not break the write before the Iceberg
        table has the column."""
        client = FakeAthena()
        _store(client).merge({**RECORD, "brand_new_field": "x"})
        sql, _wg = client.queries[0]
        assert "brand_new_field" not in sql
        assert "'x'" not in sql

    def test_absent_optional_columns_are_omitted(self) -> None:
        client = FakeAthena()
        record = {k: v for k, v in RECORD.items() if k != "count"}
        _store(client).merge(record)
        sql, _wg = client.queries[0]
        assert '"count"' not in sql
        assert sql.count("CAST(") == 5


class TestNullKeyIsRejected:
    @pytest.mark.parametrize("value", [None, ""])
    def test_an_unusable_key_is_rejected(self, value) -> None:
        """A NULL or empty predicate value matches nothing, so every
        re-delivery would insert another row. Hard error rather than a silent
        append."""
        client = FakeAthena()
        with pytest.raises(ValueError, match="natural key column 'fact_id' is required"):
            _store(client).merge({**RECORD, "fact_id": value})
        assert client.queries == []

    def test_a_missing_key_is_rejected(self) -> None:
        client = FakeAthena()
        record = {k: v for k, v in RECORD.items() if k != "fact_id"}
        with pytest.raises(ValueError, match="natural key column 'fact_id' is required"):
            _store(client).merge(record)
        assert client.queries == []


class TestEmptyAndNullColumnsAreOmitted:
    """Empty/None columns are omitted, which yields SQL NULL on INSERT.

    Both of these are REGRESSION tests against real failures found by invoking
    the deployed archiver, not by any unit test (in the ExecutionParameters
    era an empty value failed the ENTIRE merge, and a None once rendered as
    the four-character string ``"NULL"`` that every downstream ``IS NULL``
    check would miss). Omission stays the only correct answer: NULL on
    INSERT, unchanged on UPDATE.
    """

    def test_an_empty_non_key_column_is_omitted_not_bound(self) -> None:
        client = FakeAthena()
        _store(client).merge({**RECORD, "amount": ""})
        sql, _wg = client.queries[0]
        assert '"amount"' not in sql

    def test_a_null_non_key_column_is_omitted_not_bound(self) -> None:
        client = FakeAthena()
        _store(client).merge({**RECORD, "amount": None})
        sql, _wg = client.queries[0]
        assert "'NULL'" not in sql
        assert '"amount"' not in sql

    def test_the_remaining_columns_still_write(self) -> None:
        client = FakeAthena()
        _store(client).merge({**RECORD, "amount": None})
        sql, _wg = client.queries[0]
        assert '"fact_id"' in sql
        assert "CAST(" in sql

    def test_rendering_an_empty_value_is_a_programming_error(self) -> None:
        """Guards the invariant directly: nothing should reach the renderer with a
        value it cannot express."""
        from shared_utilities.cold_store import _sql_value

        for bad in (None, ""):
            with pytest.raises(ValueError, match="must be omitted from the MERGE"):
                _sql_value(bad)


CONFLICT = "ICEBERG_COMMIT_ERROR: Failed to commit Iceberg update to table"


class ConflictingAthena(FakeAthena):
    """The first ``conflicts`` statements fail with a commit conflict, then every one succeeds."""

    def __init__(self, conflicts: int, reason: str = CONFLICT):
        super().__init__()
        self._conflicts = conflicts
        self._conflict_reason = reason

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        self.get_calls += 1
        if self.get_calls <= self._conflicts:
            return {
                "QueryExecution": {
                    "Status": {"State": "FAILED", "StateChangeReason": self._conflict_reason}
                }
            }
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}


class TestCommitConflictsAreRetried:
    @pytest.fixture(autouse=True)
    def _sleeps(self, monkeypatch):
        self.sleeps: list[float] = []
        monkeypatch.setattr("shared_utilities.cold_store.time.sleep", self.sleeps.append)

    @pytest.mark.parametrize("call", ["merge", "merge_batch", "delete_before", "delete_where"])
    def test_a_conflict_is_retried_with_a_warning_and_then_succeeds(self, call, caplog) -> None:
        client = ConflictingAthena(conflicts=2)
        store = _store(client)
        with caplog.at_level("INFO", logger="shared_utilities.cold_store"):
            {
                "merge": lambda: store.merge(RECORD),
                "merge_batch": lambda: store.merge_batch([RECORD]),
                "delete_before": lambda: store.delete_before(column="occurred_at", value="x"),
                "delete_where": lambda: store.delete_where(column="dimension", value="x"),
            }[call]()
        assert len(client.queries) == 3
        assert len(self.sleeps) == 2
        levels = [r.levelname for r in caplog.records]
        assert levels.count("WARNING") == 2 and "ERROR" not in levels

    def test_backoff_is_jittered_and_bounded(self, monkeypatch) -> None:
        monkeypatch.setattr("shared_utilities.cold_store.random.uniform", lambda _a, b: b)
        with pytest.raises(ColdStoreError):
            _store(ConflictingAthena(conflicts=99)).merge(RECORD)
        assert self.sleeps == [2.0, 4.0, 8.0] + [cold_store.COMMIT_BACKOFF_CAP_S] * (
            cold_store.COMMIT_ATTEMPTS - 4
        )
        assert max(self.sleeps) <= cold_store.COMMIT_BACKOFF_CAP_S

    def test_retries_are_bounded_and_the_last_failure_raises(self, caplog) -> None:
        client = ConflictingAthena(conflicts=99)
        with (
            caplog.at_level("INFO", logger="shared_utilities.cold_store"),
            pytest.raises(ColdStoreError, match="ICEBERG_COMMIT_ERROR"),
        ):
            _store(client).merge(RECORD)
        assert len(client.queries) == cold_store.COMMIT_ATTEMPTS
        assert "ERROR" not in [r.levelname for r in caplog.records]

    def test_other_failures_are_not_retried(self) -> None:
        client = ConflictingAthena(conflicts=99, reason="SYNTAX_ERROR: bad")
        with pytest.raises(ColdStoreError, match="SYNTAX_ERROR"):
            _store(client).merge(RECORD)
        assert len(client.queries) == 1 and not self.sleeps


class TestFailuresRaise:
    def test_failed_query_raises(self) -> None:
        """The archival sequence must not delete the warm copy on a failed cold
        write."""
        client = FakeAthena(state="FAILED", reason="ICEBERG_COMMIT_ERROR")
        with pytest.raises(ColdStoreError, match="ICEBERG_COMMIT_ERROR"):
            _store(client).merge(RECORD)

    def test_cancelled_query_raises(self) -> None:
        client = FakeAthena(state="CANCELLED")
        with pytest.raises(ColdStoreError, match="CANCELLED"):
            _store(client).merge(RECORD)

    def test_start_failure_raises(self) -> None:
        class Broken(FakeAthena):
            def start_query_execution(self, **_kwargs):
                raise RuntimeError("throttled")

        with pytest.raises(ColdStoreError, match="failed to start"):
            _store(Broken()).merge(RECORD)

    def test_timeout_raises_rather_than_assuming_success(self) -> None:
        """Assuming success here loses the record. MERGE makes the retry safe."""
        client = FakeAthena(state="RUNNING")
        with pytest.raises(ColdStoreError, match="still RUNNING"):
            _store(client, timeout_s=0).merge(RECORD)

    def test_polls_until_terminal(self) -> None:
        client = FakeAthena(states=["QUEUED", "RUNNING", "SUCCEEDED"])
        _store(client).merge(RECORD)
        assert client.get_calls == 3


class TestIdentifiersAreValidated:
    @pytest.mark.parametrize(
        "bad",
        ['cost"; DROP TABLE x; --', "cost facts", "1facts", "", "a" * 200],
    )
    def test_bad_table_name_is_rejected(self, bad: str) -> None:
        with pytest.raises(ValueError, match="invalid table"):
            _store(FakeAthena(), table=bad)

    def test_bad_database_name_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="invalid database"):
            _store(FakeAthena(), database="agents-cost")  # hyphen not allowed

    def test_bad_column_name_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="invalid column"):
            _store(FakeAthena(), column_types={"tenant_id": "varchar", "a b": "varchar"})

    def test_bad_type_is_rejected(self) -> None:
        """The type is interpolated inside CAST, so it is allowlisted by shape."""
        with pytest.raises(ValueError, match="unsupported Athena type"):
            _store(
                FakeAthena(),
                column_types={"tenant_id": "varchar", "fact_id": "varchar) FROM x; --"},
            )

    def test_decimal_type_is_accepted(self) -> None:
        _store(
            FakeAthena(), column_types={"tenant_id": "decimal(38, 12)"}, key_columns=("tenant_id",)
        )

    def test_key_must_exist_in_the_schema(self) -> None:
        with pytest.raises(ValueError, match="key_columns not present"):
            _store(FakeAthena(), key_columns=("tenant_id", "nope"))

    def test_empty_schema_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="column_types is required"):
            _store(FakeAthena(), column_types={})

    def test_workgroup_is_required(self) -> None:
        with pytest.raises(ValueError, match="workgroup is required"):
            _store(FakeAthena(), workgroup="")

    @pytest.mark.parametrize(
        "bad",
        [
            'x"."evil"."table',  # re-targets the whole statement
            "s3tablescatalog/bucket/extra",
            "s3tablescatalog; DROP TABLE x",
            "/leading-slash",
            "",
        ],
    )
    def test_bad_catalog_is_rejected(self, bad: str) -> None:
        """The catalog is interpolated like any other identifier, and it now
        arrives from an environment variable — so a catalog of ``x"."y`` would
        otherwise silently point the MERGE at a different table."""
        with pytest.raises(ValueError, match="invalid catalog"):
            _store(FakeAthena(), catalog=bad)

    @pytest.mark.parametrize(
        "good",
        ["awsdatacatalog", "s3tablescatalog", "s3tablescatalog/ml2-dev-cold"],
    )
    def test_the_s3tables_catalog_form_is_accepted(self, good: str) -> None:
        """S3 Tables is addressed as ``s3tablescatalog/{table_bucket}``, so the
        slash and the bucket's hyphens are legitimate and must not be rejected —
        the bare catalog name resolves to no bucket at all."""
        _store(FakeAthena(), catalog=good)


class TestNoDomainKnowledge:
    def test_the_same_adapter_serves_pipeline_executions(self) -> None:
        """If this needed cost-specific fields it would not be shared middleware.
        The pipelines natural key is (tenant_id, execution_id, step_name, epoch)."""
        client = FakeAthena()
        store = _store(
            client,
            database="pipeline_executions",
            table="executions",
            column_types={
                "tenant_id": "varchar",
                "execution_id": "varchar",
                "step_name": "varchar",
                "epoch": "bigint",
                "status": "varchar",
            },
            key_columns=("tenant_id", "execution_id", "step_name", "epoch"),
        )
        store.merge(
            {
                "tenant_id": "t-1",
                "execution_id": "e-1",
                "step_name": "transcode",
                "epoch": 1,
                "status": "SUCCEEDED",
            }
        )
        sql = client.queries[0][0]
        assert '"pipeline_executions"."executions"' in sql
        assert 't."epoch" = s."epoch"' in sql


class TestTypesTheMergeCannotWrite:
    """``timestamp``/``date`` are refused at construction, not at TTL-expiry time.

    Every value is rendered as ``CAST(<literal> AS <type>)`` from a string, and
    Trino's ``CAST(VARCHAR AS TIMESTAMP)`` accepts only ``YYYY-MM-DD HH:MM:SS`` —
    it rejects both the ``T`` separator and the ``+00:00`` offset that
    ``datetime.now(UTC).isoformat()`` produces, which is the form every timestamp
    in this platform carries.

    A mapping declaring one would deploy cleanly and then fail every archival
    MERGE — in the archiver, at TTL-expiry time, against the last remaining copy
    of the record. That is the worst possible place to find out, so it is a
    construction error instead.
    """

    @pytest.mark.parametrize("bad_type", ["timestamp", "TIMESTAMP", " timestamp ", "date"])
    def test_declaring_one_is_refused(self, bad_type: str) -> None:
        with pytest.raises(ValueError, match="cannot be written through a bound parameter"):
            _store(FakeAthena(), column_types={**COLUMNS, "occurred_at": bad_type})

    def test_the_message_says_what_to_declare_instead(self) -> None:
        with pytest.raises(ValueError, match="varchar"):
            _store(FakeAthena(), column_types={**COLUMNS, "occurred_at": "timestamp"})

    def test_an_iso_timestamp_in_a_varchar_column_is_written_as_given(self) -> None:
        """The form every cold mapping uses, and the one that actually works.

        Asserted with the exact offset spelling the review expected to fail: it
        round-trips because the column is varchar, which is why the live cold tier
        holds rows stamped ``2026-08-13T19:53:16.847461+00:00``.
        """
        client = FakeAthena()
        store = _store(client, column_types={**COLUMNS, "occurred_at": "varchar"})
        store.merge({**RECORD, "occurred_at": "2026-08-13T19:53:16.847461+00:00"})

        sql, _wg = client.queries[0]
        assert "CAST('2026-08-13T19:53:16.847461+00:00' AS varchar) AS \"occurred_at\"" in sql

    def test_other_types_are_still_accepted(self) -> None:
        # The guard is a denylist of two, not a narrowing of the type allowlist.
        _store(FakeAthena(), column_types={**COLUMNS, "flag": "boolean", "n": "bigint"})


class TestSqlStringLiteral:
    """An Athena ``?`` is not a bound value — the parameter text is substituted and
    evaluated as a SQL expression. Measured against real Athena with
    ``SELECT CAST(? AS VARCHAR)``: ``2026-07-15`` came back as ``2004`` (evaluated
    as 2026 - 7 - 15), ``1+1`` as ``2``, and ``upper('ab')`` as ``AB`` — a function
    call actually ran. So a value reaching SQL must be validated and quoted, not
    trusted to a placeholder."""

    def test_a_plain_value_is_quoted(self) -> None:
        assert sql_string_literal("default") == "'default'"

    def test_a_date_survives_as_text(self) -> None:
        # The whole point: as a parameter this became the integer 2004.
        assert sql_string_literal("2026-07-15") == "'2026-07-15'"

    def test_a_quote_is_doubled_not_escaped_with_a_backslash(self) -> None:
        # Doubling is the only escape Trino string literals define.
        assert sql_string_literal("O'Brien") == "'O''Brien'"

    def test_an_injection_attempt_stays_one_literal(self) -> None:
        out = sql_string_literal("t'; DROP TABLE x--")
        assert out == "'t''; DROP TABLE x--'"
        assert out.count("'") % 2 == 0

    @pytest.mark.parametrize("bad", ["a\x00b", "a\nb", "a\tb", "a\rb"])
    def test_control_characters_are_refused(self, bad: str) -> None:
        with pytest.raises(ValueError, match="control characters"):
            sql_string_literal(bad)

    def test_a_backslash_is_refused_rather_than_escaped(self) -> None:
        with pytest.raises(ValueError, match="backslashes"):
            sql_string_literal("a\\b")

    def test_the_kind_names_the_offending_field(self) -> None:
        with pytest.raises(ValueError, match="tenant_id"):
            sql_string_literal("a\\b", "tenant_id")

    def test_an_empty_value_is_still_a_literal(self) -> None:
        # Callers that must reject empty do so themselves, with their own message;
        # this helper's job is quoting, not policy.
        assert sql_string_literal("") == "''"
