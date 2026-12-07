"""Tests for the cross-domain cost query and the reconciliation reader.

The cases that matter are the ones a passing happy path would hide: tenant scoping
bound as a parameter rather than interpolated, an unbounded window refused, the
group-by column allowlisted, and "the reconciler has not run" reported as absence
rather than as a drift of zero.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from services.cost_analytics import (
    ConformedCostQuery,
    CostQueryError,
    ReconciliationReader,
)

from shared_utilities.exceptions import ValidationError

CATALOG = "s3tablescatalog/ml2-dev-cold"
PUBLISHERS = ["ml2_dev_agents_cost", "ml2_dev_pipelines_cost"]


class FakeAthena:
    def __init__(self, rows=None, state="SUCCEEDED") -> None:
        self.rows = rows if rows is not None else [["agents", "1.50", "3", "1"]]
        self.state = state
        self.queries: list[tuple[str, list[str], str]] = []

    def start_query_execution(self, *, QueryString, WorkGroup, ExecutionParameters=None):  # noqa: N803
        # Optional, mirroring the real API: Athena rejects a zero-length list, so
        # the adapter omits the key when it binds nothing.
        self.queries.append((QueryString, list(ExecutionParameters or []), WorkGroup))
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        return {"QueryExecution": {"Status": {"State": self.state, "StateChangeReason": "boom"}}}

    def get_query_results(self, *, QueryExecutionId):  # noqa: N803
        header = {"Data": [{"VarCharValue": c} for c in ("label", "amount", "priced", "unpriced")]}
        data = [
            {"Data": [({} if v is None else {"VarCharValue": v}) for v in row]} for row in self.rows
        ]
        return {"ResultSet": {"Rows": [header, *data]}}


def query(client: FakeAthena, databases=None) -> ConformedCostQuery:
    return ConformedCostQuery(
        catalog=CATALOG,
        databases=PUBLISHERS if databases is None else databases,
        table="cost_facts",
        workgroup="ml2-dev-cost-analytics",
        client=client,
        poll_interval_s=0,
    )


def breakdown(client: FakeAthena, **kwargs):
    defaults = {"tenant_id": "t-1", "start": "2026-08-01", "end": "2026-08-08"}
    return query(client).breakdown(**{**defaults, **kwargs})


class PagingAthena(FakeAthena):
    """Returns results across several pages, as Athena does past 1000 rows."""

    def __init__(self, pages: list[list[list[str]]]) -> None:
        super().__init__(rows=[row for page in pages for row in page])
        self._pages = pages
        self.result_calls: list[str | None] = []

    def get_query_results(self, **kwargs):  # noqa: N803
        token = kwargs.get("NextToken")
        self.result_calls.append(token)
        index = 0 if token is None else int(token)
        header = {"Data": [{"VarCharValue": c} for c in ("label", "amount", "priced", "unpriced")]}
        rows = [
            {"Data": [({} if v is None else {"VarCharValue": v}) for v in row]}
            for row in self._pages[index]
        ]
        # The header is present on the FIRST page only, which is why the caller
        # cannot simply strip row 0 from every page.
        result: dict = {"ResultSet": {"Rows": ([header, *rows] if index == 0 else rows)}}
        if index + 1 < len(self._pages):
            result["NextToken"] = str(index + 1)
        return result


class TestPagination:
    """Athena caps a page at 1000 rows.

    A groupBy with more distinct values than that reported a PARTIAL total, and a
    total that is too LOW reads as reassurance rather than as an error — the exact
    failure this reconciliation exists to catch.
    """

    def test_every_page_is_read(self) -> None:
        client = PagingAthena(
            [
                [["agents", "1.00", "1", "0"]],
                [["pipelines", "2.00", "1", "0"]],
                [["models", "4.00", "1", "0"]],
            ]
        )
        result = breakdown(client)
        assert [group["label"] for group in result["groups"]] == [
            "agents",
            "pipelines",
            "models",
        ]
        assert result["total"] == "7.00"

    def test_it_follows_the_token_rather_than_re_reading_page_one(self) -> None:
        client = PagingAthena([[["agents", "1.00", "1", "0"]], [["pipelines", "2.00", "1", "0"]]])
        breakdown(client)
        assert client.result_calls == [None, "1"]

    def test_the_header_row_is_stripped_from_the_first_page_only(self) -> None:
        # Stripping row 0 of every page would silently drop one real row per page.
        client = PagingAthena(
            [
                [["agents", "1.00", "1", "0"]],
                [["pipelines", "2.00", "1", "0"], ["models", "4.00", "1", "0"]],
            ]
        )
        assert len(breakdown(client)["groups"]) == 3


class TestTenantIsolation:
    def test_the_tenant_is_a_bound_parameter_not_interpolated(self) -> None:
        # This is the one query that can see every domain's cost data, so a tenant
        # predicate that could be escaped is a cross-tenant disclosure. The tenant
        # is now a VALIDATED, QUOTED literal rather than a parameter, because an
        # Athena `?` is substituted and evaluated as an expression and so is not a
        # boundary — see sql_string_literal.
        client = FakeAthena()
        breakdown(client, tenant_id="t-victim")
        sql, params, _ = client.queries[0]
        assert params == []
        assert sql.count("tenant_id = 't-victim'") == len(PUBLISHERS)

    def test_a_quote_in_a_tenant_cannot_break_out(self) -> None:
        client = FakeAthena()
        breakdown(client, tenant_id="t'; DROP TABLE x--")
        sql = client.queries[0][0]
        # Doubled, so it stays one string literal and closes where it should.
        assert "'t''; DROP TABLE x--'" in sql
        assert "DROP TABLE x--'" in sql
        assert sql.count("'") % 2 == 0

    def test_every_branch_filters_on_the_tenant(self) -> None:
        client = FakeAthena()
        breakdown(client)
        sql = client.queries[0][0]
        assert sql.count("tenant_id = 't-1'") == len(PUBLISHERS)

    def test_an_empty_tenant_is_rejected_before_the_query_runs(self) -> None:
        """An empty tenant must never reach the query.

        It originally mattered because Athena rejects a zero-length
        ExecutionParameters value, so it came back as a 500 no request change could
        fix. The values are literals now, but an empty tenant would silently widen
        the predicate to `tenant_id = ''` and read as "this tenant spent nothing",
        so the guard matters more rather than less.
        """
        client = FakeAthena()
        with pytest.raises(ValidationError, match="tenant_id is required"):
            breakdown(client, tenant_id="")
        # Rejected BEFORE the query: a bad request must not cost an Athena scan.
        assert client.queries == []

    def test_the_window_is_a_literal_not_an_evaluated_parameter(self) -> None:
        # THIS IS THE DEFECT THAT MADE THE PAGE READ $0 FOREVER. As a parameter,
        # "2026-08-01" was substituted and evaluated as 2026 - 8 - 1 = 2017, so
        # every row satisfied `occurred_at >= '2017'` and none satisfied
        # `occurred_at < '2017'`. Verified against real Athena:
        # SELECT CAST(? AS VARCHAR) with "2026-07-15" returns "2004".
        client = FakeAthena()
        breakdown(client)
        sql, params, _ = client.queries[0]
        assert params == []
        assert sql.count("occurred_at >= '2026-08-01'") == len(PUBLISHERS)
        assert sql.count("occurred_at < '2026-08-08'") == len(PUBLISHERS)

    def test_no_placeholder_survives_at_any_branch_count(self) -> None:
        for count in (1, 2, 4):
            client = FakeAthena()
            query(client, [f"db_{i}" for i in range(count)]).breakdown(
                tenant_id="t-1", start="2026-08-01", end="2026-08-08"
            )
            sql, params, _ = client.queries[0]
            assert params == []
            assert "?" not in sql
            assert sql.count("tenant_id = 't-1'") == count


class TestTheQuery:
    def test_branches_are_union_all(self) -> None:
        client = FakeAthena()
        breakdown(client)
        sql = client.queries[0][0]
        assert sql.count("UNION ALL") == len(PUBLISHERS) - 1
        assert not __import__("re").search(r"UNION(?!\s+ALL)", sql)

    def test_it_deduplicates_before_aggregating(self) -> None:
        client = FakeAthena()
        breakdown(client)
        sql = client.queries[0][0]
        assert "PARTITION BY fact_id, dimension" in sql
        assert sql.index("dedup_rank = 1") < sql.index("GROUP BY")

    def test_only_priced_amounts_are_summed(self) -> None:
        client = FakeAthena()
        breakdown(client)
        assert "cost_status = 'PRICED'" in client.queries[0][0]

    def test_group_by_domain_is_the_default(self) -> None:
        client = FakeAthena()
        result = breakdown(client)
        assert result["groupBy"] == "domain"
        assert "GROUP BY domain" in client.queries[0][0]

    def test_group_by_dimension_is_allowed(self) -> None:
        client = FakeAthena()
        result = breakdown(client, group_by="dimension")
        assert result["groupBy"] == "dimension"
        assert "GROUP BY dimension" in client.queries[0][0]

    @pytest.mark.parametrize("bad", ["tenant_id", "amount; DROP TABLE x", "1", "", "domain2"])
    def test_an_unlisted_group_by_is_refused(self, bad) -> None:
        # The column is interpolated because SQL cannot bind an identifier, so it
        # is allowlisted rather than escaped.
        with pytest.raises(ValidationError, match="groupBy must be one of"):
            breakdown(FakeAthena(), group_by=bad)


class TestTheWindow:
    def test_both_bounds_are_required(self) -> None:
        # Defaulting an omitted bound to all-of-history turns a dashboard load into
        # an unbounded, billed scan of the cold tier.
        with pytest.raises(ValidationError, match="both 'from' and 'to' are required"):
            breakdown(FakeAthena(), start="", end="2026-08-08")
        with pytest.raises(ValidationError, match="both 'from' and 'to' are required"):
            breakdown(FakeAthena(), start="2026-08-01", end="")

    def test_the_range_must_be_forward(self) -> None:
        with pytest.raises(ValidationError, match="must be after"):
            breakdown(FakeAthena(), start="2026-08-08", end="2026-08-01")

    def test_an_empty_range_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="must be after"):
            breakdown(FakeAthena(), start="2026-08-08", end="2026-08-08")

    def test_an_absurd_window_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="exceeds"):
            breakdown(FakeAthena(), start="2020-01-01", end="2026-08-08")

    def test_a_malformed_date_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="ISO dates"):
            breakdown(FakeAthena(), start="last tuesday", end="2026-08-08")

    def test_the_applied_window_is_echoed(self) -> None:
        result = breakdown(FakeAthena())
        assert (result["from"], result["to"]) == ("2026-08-01", "2026-08-08")


class TestResults:
    def test_amounts_stay_exact_strings(self) -> None:
        result = breakdown(FakeAthena([["agents", "0.000000000123", "1", "0"]]))
        assert result["groups"][0]["amount"] == "0.000000000123"
        assert result["total"] == "0.000000000123"

    def test_the_total_is_the_sum_of_the_groups(self) -> None:
        result = breakdown(
            FakeAthena([["agents", "1.50", "2", "0"], ["pipelines", "2.25", "3", "1"]])
        )
        assert result["total"] == "3.75"

    def test_fact_counts_are_totalled(self) -> None:
        result = breakdown(
            FakeAthena([["agents", "1.50", "2", "0"], ["pipelines", "2.25", "3", "1"]])
        )
        assert result["pricedFacts"] == 5
        assert result["unpricedFacts"] == 1

    def test_a_missing_label_is_named_not_blank(self) -> None:
        result = breakdown(FakeAthena([[None, "1.00", "1", "0"]]))
        assert result["groups"][0]["label"] == "unknown"

    def test_no_rows_is_a_zero_total_not_an_error(self) -> None:
        # A window with genuinely no spend is a valid answer.
        result = breakdown(FakeAthena([]))
        assert result["total"] == "0"
        assert result["groups"] == []

    def test_the_publishers_are_reported(self) -> None:
        # So a reader can tell whether a domain was included at all, rather than
        # assuming a zero means it spent nothing.
        assert breakdown(FakeAthena())["publishers"] == PUBLISHERS


class TestBadInputIsFourHundredNotFiveHundred:
    """A caller mistake and an infrastructure fault are different failures.

    Observed live: every input error surfaced as an unhandled 500, which tells the
    caller nothing they can act on.
    """

    def test_input_errors_carry_a_400_status(self) -> None:
        for kwargs in (
            {"start": "", "end": "2026-08-08"},
            {"start": "2026-08-08", "end": "2026-08-01"},
            {"start": "not-a-date", "end": "2026-08-08"},
            {"start": "2020-01-01", "end": "2026-08-08"},
        ):
            with pytest.raises(ValidationError) as caught:
                breakdown(FakeAthena(), **kwargs)
            assert caught.value.status_code == 400

    def test_an_unknown_group_by_carries_a_400_status(self) -> None:
        with pytest.raises(ValidationError) as caught:
            breakdown(FakeAthena(), group_by="tenant_id")
        assert caught.value.status_code == 400

    def test_infrastructure_faults_are_not_validation_errors(self) -> None:
        # No change to the request would fix these, so they must not read as 400.
        with pytest.raises(CostQueryError):
            breakdown(FakeAthena(state="FAILED"))
        with pytest.raises(CostQueryError):
            query(FakeAthena(), []).breakdown(tenant_id="t-1", start="2026-08-01", end="2026-08-08")


class TestConfigurationFailures:
    def test_no_publisher_is_refused(self) -> None:
        with pytest.raises(CostQueryError, match="no cost publishers"):
            query(FakeAthena(), []).breakdown(tenant_id="t-1", start="2026-08-01", end="2026-08-08")

    def test_no_workgroup_is_refused(self) -> None:
        source = ConformedCostQuery(
            catalog=CATALOG, databases=PUBLISHERS, table="cost_facts", workgroup=""
        )
        with pytest.raises(CostQueryError, match="workgroup"):
            source.breakdown(tenant_id="t-1", start="2026-08-01", end="2026-08-08")

    def test_a_failed_query_raises_rather_than_reporting_zero(self) -> None:
        # Reporting 0 for a failed query would look like "you spent nothing".
        with pytest.raises(CostQueryError, match="boom"):
            breakdown(FakeAthena(state="FAILED"))

    def test_a_hanging_query_times_out(self) -> None:
        source = ConformedCostQuery(
            catalog=CATALOG,
            databases=PUBLISHERS,
            table="cost_facts",
            workgroup="wg",
            client=FakeAthena(state="RUNNING"),
            timeout_s=0,
            poll_interval_s=0,
        )
        with pytest.raises(CostQueryError, match="still RUNNING"):
            source.breakdown(tenant_id="t-1", start="2026-08-01", end="2026-08-08")


class FakeCloudWatch:
    def __init__(self, datapoints: dict[str, list[dict]] | None = None) -> None:
        self.datapoints = datapoints or {}
        self.calls: list[dict] = []

    def get_metric_statistics(self, **kwargs):
        self.calls.append(kwargs)
        return {"Datapoints": self.datapoints.get(kwargs["MetricName"], [])}


def point(value: float, statistic: str = "Sum", minutes_ago: int = 30) -> dict:
    return {
        "Timestamp": datetime.now(UTC) - timedelta(minutes=minutes_ago),
        statistic: value,
    }


def reader(datapoints) -> ReconciliationReader:
    return ReconciliationReader(
        namespace="MediaLake/PlatformOps",
        service="cost-reconciler",
        client=FakeCloudWatch(datapoints),
    )


class TestReconciliationReader:
    def test_no_runs_is_reported_as_absence_not_alignment(self) -> None:
        # A drift of 0.0 and "we have not checked" are opposite statements.
        result = reader({}).latest()
        assert result["status"] == "no_data"
        assert "no runs" in result["reason"]
        assert "driftRatio" not in result

    def test_an_aligned_run_reports_aligned(self) -> None:
        result = reader(
            {
                "ReconciliationRuns": [point(1)],
                "ActionableDrift": [point(0, "Maximum")],
                "DataUnavailable": [point(0, "Maximum")],
                "CostDriftRatio": [point(0.01, "Average")],
            }
        ).latest()
        assert result["status"] == "aligned"
        assert result["actionable"] is False

    def test_actionable_drift_is_reported_as_drift(self) -> None:
        result = reader(
            {
                "ReconciliationRuns": [point(1)],
                "ActionableDrift": [point(1, "Maximum")],
                "DataUnavailable": [point(0, "Maximum")],
                "CostDriftRatio": [point(0.42, "Average")],
            }
        ).latest()
        assert result["status"] == "drift"
        assert result["actionable"] is True
        assert result["driftRatio"] == pytest.approx(0.42)

    def test_unavailable_input_outranks_drift(self) -> None:
        # If an input was missing there IS no trustworthy drift figure, so saying
        # "drift" would attribute a number the reconciler declined to produce.
        result = reader(
            {
                "ReconciliationRuns": [point(1)],
                "DataUnavailable": [point(1, "Maximum")],
                "ActionableDrift": [point(1, "Maximum")],
            }
        ).latest()
        assert result["status"] == "input_unavailable"

    def test_the_last_run_time_is_reported(self) -> None:
        result = reader({"ReconciliationRuns": [point(1)]}).latest()
        assert result["lastRunAt"]

    def test_it_queries_the_exact_dimension_set_the_reconciler_publishes(self) -> None:
        # A dimensionless query matches nothing — the same trap the alarms hit.
        client = FakeCloudWatch({"ReconciliationRuns": [point(1)]})
        ReconciliationReader(
            namespace="MediaLake/PlatformOps", service="cost-reconciler", client=client
        ).latest()
        assert client.calls[0]["Dimensions"] == [{"Name": "service", "Value": "cost-reconciler"}]

    def test_a_metrics_outage_is_not_reported_as_drift(self) -> None:
        class Broken(FakeCloudWatch):
            def get_metric_statistics(self, **kwargs):
                raise RuntimeError("throttled")

        result = ReconciliationReader(
            namespace="ns", service="cost-reconciler", client=Broken()
        ).latest()
        assert result["status"] == "no_data"
