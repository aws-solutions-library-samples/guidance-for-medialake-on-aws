"""Tests for the Athena computed-spend adapter.

The load-bearing distinction is between "no facts existed" and "facts existed but
none could be priced". Both make ``SUM`` return NULL, and collapsing them loses
the one piece of information that explains a shortfall against the bill.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from domain.cost_reconciliation import SpendWindow
from infra.computed_spend import AthenaComputedSpend

WINDOW = SpendWindow(start=date(2026, 8, 8), end=date(2026, 8, 9))

#: The REAL federated catalog form. The first version of these tests used
#: ``awsdatacatalog``, which is a plain identifier — so a validator that rejected
#: the slash in every actual S3 Tables catalog passed every test and failed on the
#: first live invocation.
CATALOG = "s3tablescatalog/ml2-dev-cold"


class FakeAthena:
    def __init__(self, rows: list[list[str | None]], state: str = "SUCCEEDED") -> None:
        self.rows = rows
        self.state = state
        self.queries: list[tuple[str, list[str], str]] = []

    def start_query_execution(self, *, QueryString, WorkGroup, ExecutionParameters=None):  # noqa: N803
        # `ExecutionParameters` is now OPTIONAL, mirroring the real API: Athena
        # rejects a zero-length list, so the adapter omits the key when it has no
        # parameters to bind. A fake that required it would have hidden that.
        self.queries.append((QueryString, list(ExecutionParameters or []), WorkGroup))
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        return {"QueryExecution": {"Status": {"State": self.state, "StateChangeReason": "boom"}}}

    def get_query_results(self, *, QueryExecutionId):  # noqa: N803
        header = {"Data": [{"VarCharValue": c} for c in ("total", "priced", "unpriced")]}
        data = [
            {"Data": [({} if v is None else {"VarCharValue": v}) for v in row]} for row in self.rows
        ]
        return {"ResultSet": {"Rows": [header, *data]}}


def source(client: FakeAthena) -> AthenaComputedSpend:
    return AthenaComputedSpend(
        catalog=CATALOG,
        databases=["ml2_dev_agents_cost"],
        table="cost_facts",
        workgroup="ml2-dev-cost-analytics",
        client=client,
        poll_interval_s=0,
    )


class TestTheQuery:
    def test_the_window_is_a_quoted_literal_not_a_parameter(self) -> None:
        # THIS TEST PREVIOUSLY PINNED THE BUG. It asserted the bounds were bound
        # as ExecutionParameters, which is precisely what broke: an Athena `?` is
        # substituted as an expression and evaluated, so "2026-08-08" arrived as
        # the integer 2026 - 8 - 8 = 2010. Every row then satisfied
        # `occurred_at >= '2010'` and none satisfied `occurred_at < '2010'`, so the
        # adapter reported "no facts in window" for every window and the
        # reconciler read that as COMPUTED_DATA_MISSING on every run.
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        sql, params, _ = client.queries[0]
        assert params == []
        assert "'2026-08-08'" in sql
        assert "'2026-08-09'" in sql

    def test_no_placeholder_survives_in_the_query(self) -> None:
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        assert "?" not in client.queries[0][0]

    def test_the_range_is_half_open(self) -> None:
        # A fact at exactly midnight belongs to the next window, never both.
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        sql = client.queries[0][0]
        assert "occurred_at >= '2026-08-08'" in sql
        assert "occurred_at < '2026-08-09'" in sql

    def test_only_priced_facts_are_summed(self) -> None:
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        assert "cost_status = 'PRICED'" in client.queries[0][0]

    def test_the_unpriced_count_is_the_complement_not_an_inequality(self) -> None:
        """``cost_status <> 'PRICED'`` is NULL for a NULL status, and COUNT_IF
        ignores NULL — so such a row landed in NEITHER column while also
        contributing nothing to SUM, and vanished from the very counts that exist
        to explain the drift. The cold column is nullable by construction, so this
        depended on every archiver always writing the status.
        """
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        sql = client.queries[0][0]
        assert "COUNT(*) - COUNT_IF(cost_status = 'PRICED') AS unpriced" in sql
        assert "cost_status <> " not in sql

    def test_there_is_no_dedup_step(self) -> None:
        # The cold tier MERGEs on (tenant_id, fact_id), so duplicates cannot
        # exist. A DISTINCT here would imply they can and hide a real bug.
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        assert "DISTINCT" not in client.queries[0][0].upper()

    def test_the_table_is_fully_qualified(self) -> None:
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        assert f'"{CATALOG}"."ml2_dev_agents_cost"."cost_facts"' in client.queries[0][0]

    def test_it_runs_in_the_configured_workgroup(self) -> None:
        client = FakeAthena([["1.00", "5", "0"]])
        source(client).fetch(WINDOW)
        assert client.queries[0][2] == "ml2-dev-cost-analytics"


class TestParsing:
    def test_a_total_is_returned_exactly(self) -> None:
        result = source(FakeAthena([["12.340000000000", "5", "0"]])).fetch(WINDOW)
        assert result.amount == Decimal("12.340000000000")

    def test_the_full_twelve_places_survive(self) -> None:
        result = source(FakeAthena([["0.000000000001", "1", "0"]])).fetch(WINDOW)
        assert result.amount == Decimal("0.000000000001")

    def test_fact_counts_are_reported(self) -> None:
        result = source(FakeAthena([["12.34", "5", "3"]])).fetch(WINDOW)
        assert (result.priced_facts, result.unpriced_facts) == (5, 3)

    def test_a_genuine_zero_total_is_zero(self) -> None:
        result = source(FakeAthena([["0.000000000000", "2", "0"]])).fetch(WINDOW)
        assert result.amount == Decimal(0)

    def test_unreadable_counts_do_not_break_the_total(self) -> None:
        result = source(FakeAthena([["12.34", None, "junk"]])).fetch(WINDOW)
        assert result.amount == Decimal("12.34")
        assert (result.priced_facts, result.unpriced_facts) == (0, 0)

    def test_an_unparseable_total_is_absence(self) -> None:
        result = source(FakeAthena([["not-a-number", "5", "0"]])).fetch(WINDOW)
        assert result.amount is None
        assert "unparseable" in result.reason


class TestNullSumIsTwoDifferentThings:
    def test_no_facts_at_all_is_absence(self) -> None:
        result = source(FakeAthena([[None, "0", "0"]])).fetch(WINDOW)
        assert result.amount is None
        assert "no facts" in result.reason

    def test_facts_that_were_all_unpriced_total_zero_with_a_reason(self) -> None:
        # This is the case that explains a shortfall against the bill instead of
        # leaving it a mystery: the work happened, the rate was missing.
        result = source(FakeAthena([[None, "0", "900"]])).fetch(WINDOW)
        assert result.amount == Decimal(0)
        assert result.unpriced_facts == 900
        assert "unpriced" in result.reason

    def test_the_two_null_cases_are_distinguishable(self) -> None:
        no_facts = source(FakeAthena([[None, "0", "0"]])).fetch(WINDOW)
        all_unpriced = source(FakeAthena([[None, "0", "5"]])).fetch(WINDOW)
        assert no_facts.amount is None
        assert all_unpriced.amount is not None


class TestFailure:
    def test_no_result_row_is_absence(self) -> None:
        result = source(FakeAthena([])).fetch(WINDOW)
        assert result.amount is None
        assert "no result row" in result.reason

    def test_a_failed_query_is_absence_with_the_reason(self) -> None:
        result = source(FakeAthena([["1.00", "1", "0"]], state="FAILED")).fetch(WINDOW)
        assert result.amount is None
        assert "boom" in result.reason

    def test_a_cancelled_query_is_absence(self) -> None:
        result = source(FakeAthena([["1.00", "1", "0"]], state="CANCELLED")).fetch(WINDOW)
        assert result.amount is None

    def test_a_query_fault_does_not_propagate(self) -> None:
        class Broken(FakeAthena):
            def start_query_execution(self, **_kwargs):
                raise RuntimeError("throttled")

        source(Broken([])).fetch(WINDOW)  # must not raise

    def test_a_hanging_query_times_out_as_absence(self) -> None:
        client = FakeAthena([["1.00", "1", "0"]], state="RUNNING")
        never_settles = AthenaComputedSpend(
            catalog="awsdatacatalog",
            databases=["db"],
            table="cost_facts",
            workgroup="wg",
            client=client,
            timeout_s=0,
            poll_interval_s=0,
        )
        result = never_settles.fetch(WINDOW)
        assert result.amount is None
        assert "still RUNNING" in result.reason


class TestIdentifierValidation:
    @pytest.mark.parametrize(
        "bad",
        ['db"; DROP TABLE x --', "db name", "", "db;x", "db'x", "db/x"],
    )
    def test_an_unsafe_database_is_rejected_at_construction(self, bad) -> None:
        # Identifiers cannot be bound as parameters, so they are validated rather
        # than escaped — and validated early, not at query time.
        with pytest.raises(ValueError, match="invalid"):
            AthenaComputedSpend(
                catalog=CATALOG, databases=[bad], table="cost_facts", workgroup="wg"
            )

    def test_the_real_federated_catalog_is_accepted(self) -> None:
        # The regression: a catalog rule that forbade the slash rejected every
        # actual S3 Tables catalog while passing a test that used awsdatacatalog.
        AthenaComputedSpend(
            catalog="s3tablescatalog/ml2-dev-cold",
            databases=["ml2_dev_agents_cost"],
            table="cost_facts",
            workgroup="wg",
        )

    def test_a_plain_catalog_is_still_accepted(self) -> None:
        AthenaComputedSpend(
            catalog="awsdatacatalog", databases=["db"], table="cost_facts", workgroup="wg"
        )

    @pytest.mark.parametrize(
        "bad",
        ['x"."y', "cat/bucket/extra", "cat name", "", "cat;x"],
    )
    def test_an_unsafe_catalog_is_rejected(self, bad) -> None:
        # A catalog of ``x"."y`` would re-target the whole statement at a
        # different table, so the looser rule is still a rule.
        with pytest.raises(ValueError, match="invalid catalog"):
            AthenaComputedSpend(catalog=bad, databases=["db"], table="cost_facts", workgroup="wg")

    def test_hyphens_are_rejected_in_a_table_name(self) -> None:
        # Athena identifiers do not permit them unquoted; the cold tier never
        # creates one, so accepting it here would only mask a config error.
        with pytest.raises(ValueError, match="invalid"):
            AthenaComputedSpend(
                catalog=CATALOG, databases=["db"], table="cost-facts", workgroup="wg"
            )

    def test_every_identifier_position_is_checked(self) -> None:
        for kwargs in (
            {"catalog": "bad catalog"},
            {"databases": ["bad database"]},
            {"table": "bad table"},
        ):
            base = {"catalog": CATALOG, "databases": ["d"], "table": "t", "workgroup": "wg"}
            with pytest.raises(ValueError, match="invalid"):
                AthenaComputedSpend(**{**base, **kwargs})


class TestEnvConstruction:
    def test_it_reads_every_identifier_from_configuration(self, monkeypatch) -> None:
        from infra import computed_spend

        for key, value in {
            "COST_CATALOG": CATALOG,
            "COST_DATABASES": "ml2_dev_agents_cost",
            "COST_TABLE": "cost_facts",
            "COST_WORKGROUP": "ml2-dev-cost-analytics",
        }.items():
            monkeypatch.setenv(key, value)
        built = computed_spend.computed_spend_source_from_env()
        assert built._databases == ["ml2_dev_agents_cost"]
        assert built._table == "cost_facts"

    def test_multiple_publishers_come_from_one_comma_separated_list(self, monkeypatch) -> None:
        # Populated from the same list the conformed saved query is generated from,
        # so the two surfaces cannot disagree about which namespaces count.
        from infra import computed_spend

        for key, value in {
            "COST_CATALOG": CATALOG,
            "COST_DATABASES": "ml2_dev_agents_cost, ml2_dev_pipelines_cost ,",
            "COST_TABLE": "cost_facts",
            "COST_WORKGROUP": "wg",
        }.items():
            monkeypatch.setenv(key, value)
        built = computed_spend.computed_spend_source_from_env()
        assert built._databases == ["ml2_dev_agents_cost", "ml2_dev_pipelines_cost"]

    def test_a_missing_identifier_fails_loudly(self, monkeypatch) -> None:
        # Defaulting a table name would silently reconcile against the wrong data.
        from infra import computed_spend

        monkeypatch.delenv("COST_CATALOG", raising=False)
        with pytest.raises(KeyError):
            computed_spend.computed_spend_source_from_env()


class TestMultiplePublishers:
    """The dedup is unexercised with one publisher and load-bearing with two."""

    @staticmethod
    def two_publishers(client: FakeAthena) -> AthenaComputedSpend:
        return AthenaComputedSpend(
            catalog=CATALOG,
            databases=["ml2_dev_agents_cost", "ml2_dev_pipelines_cost"],
            table="cost_facts",
            workgroup="wg",
            client=client,
            poll_interval_s=0,
        )

    def test_every_publisher_becomes_a_union_branch(self) -> None:
        client = FakeAthena([["1.00", "5", "0"]])
        self.two_publishers(client).fetch(WINDOW)
        sql = client.queries[0][0]
        assert sql.count("UNION ALL") == 1
        assert '"ml2_dev_agents_cost"."cost_facts"' in sql
        assert '"ml2_dev_pipelines_cost"."cost_facts"' in sql

    def test_the_union_is_union_all(self) -> None:
        # Plain UNION would deduplicate on the whole row, silently merging two
        # genuinely distinct facts that happen to have identical values.
        client = FakeAthena([["1.00", "5", "0"]])
        self.two_publishers(client).fetch(WINDOW)
        sql = client.queries[0][0]
        assert "UNION ALL" in sql
        assert not __import__("re").search(r"UNION(?!\s+ALL)", sql)

    def test_the_sum_is_taken_over_deduplicated_rows(self) -> None:
        # Summing the raw union would double-count a fact two domains both report —
        # in the one number whose job is to detect miscounting.
        client = FakeAthena([["1.00", "5", "0"]])
        self.two_publishers(client).fetch(WINDOW)
        sql = client.queries[0][0]
        assert "PARTITION BY fact_id, dimension" in sql
        assert "FROM deduped" in sql

    def test_the_dedup_order_is_deterministic(self) -> None:
        # Without ORDER BY the surviving row is whichever branch the engine read
        # first, so the total could change between runs on identical data.
        client = FakeAthena([["1.00", "5", "0"]])
        self.two_publishers(client).fetch(WINDOW)
        assert "ORDER BY domain" in client.queries[0][0]

    def test_each_branch_gets_its_own_window_literal(self) -> None:
        # Every branch must carry the bounds. When they were parameters this was
        # about keeping 2N values in step with 2N placeholders; as literals the
        # requirement is the same but it can no longer silently shift by one.
        client = FakeAthena([["1.00", "5", "0"]])
        self.two_publishers(client).fetch(WINDOW)
        sql, params, _ = client.queries[0]
        assert params == []
        assert sql.count("occurred_at >= '2026-08-08'") == 2
        assert sql.count("occurred_at < '2026-08-09'") == 2

    def test_no_branch_count_reintroduces_a_placeholder(self) -> None:
        for count in (1, 2, 3, 5):
            client = FakeAthena([["1.00", "1", "0"]])
            source_n = AthenaComputedSpend(
                catalog=CATALOG,
                databases=[f"db_{i}" for i in range(count)],
                table="cost_facts",
                workgroup="wg",
                client=client,
                poll_interval_s=0,
            )
            source_n.fetch(WINDOW)
            sql, params, _ = client.queries[0]
            assert params == []
            assert "?" not in sql
            assert sql.count("occurred_at >= '2026-08-08'") == count

    def test_the_window_is_filtered_inside_each_branch(self) -> None:
        # Pruning before the window function means the engine never ranks rows it
        # is about to discard.
        client = FakeAthena([["1.00", "5", "0"]])
        self.two_publishers(client).fetch(WINDOW)
        sql = client.queries[0][0]
        assert sql.index("occurred_at >=") < sql.index("row_number()")

    def test_no_publisher_at_all_is_rejected(self) -> None:
        # Querying nothing returns no rows, which would read as "nothing was spent".
        with pytest.raises(ValueError, match="at least one publisher"):
            AthenaComputedSpend(catalog=CATALOG, databases=[], table="cost_facts", workgroup="wg")


class TestTheTotalCarriesItsCurrency:
    """The SUM adds an `amount` column without looking at `currency`, so a window
    holding two currencies produced one number that is in neither. The reconciler
    then compares that number against the bill and publishes the difference as
    drift, which is why this has to be caught on the way out rather than reasoned
    about later."""

    def test_the_currency_comes_from_the_facts(self) -> None:
        client = FakeAthena([["1.00", "5", "0", "EUR", "EUR"]])
        result = source(client).fetch(WINDOW)
        assert result.amount == Decimal("1.00")
        assert result.currency == "EUR"

    def test_mixed_currencies_produce_no_total(self) -> None:
        client = FakeAthena([["3.00", "5", "0", "EUR", "USD"]])
        result = source(client).fetch(WINDOW)
        assert result.amount is None

    def test_the_reason_names_both_currencies(self) -> None:
        client = FakeAthena([["3.00", "5", "0", "EUR", "USD"]])
        result = source(client).fetch(WINDOW)
        assert "EUR" in result.reason and "USD" in result.reason

    def test_the_fact_counts_survive_a_refusal(self) -> None:
        # The counts are still true and still explain the window, so they are
        # reported even though the total is withheld.
        client = FakeAthena([["3.00", "5", "2", "EUR", "USD"]])
        result = source(client).fetch(WINDOW)
        assert (result.priced_facts, result.unpriced_facts) == (5, 2)

    def test_a_window_with_no_priced_facts_defaults_rather_than_failing(self) -> None:
        # Both bounds are NULL when nothing was priced; that is not a mismatch.
        client = FakeAthena([[None, "0", "3", None, None]])
        result = source(client).fetch(WINDOW)
        assert result.amount == Decimal(0)
        assert result.currency == "USD"

    def test_the_currency_bounds_are_read_from_priced_rows_only(self) -> None:
        sql = FakeAthena([["1.00", "1", "0", "USD", "USD"]])
        source(sql).fetch(WINDOW)
        query = sql.queries[0][0]
        assert "MIN(CASE WHEN cost_status = 'PRICED' THEN currency END)" in query
        assert "MAX(CASE WHEN cost_status = 'PRICED' THEN currency END)" in query
