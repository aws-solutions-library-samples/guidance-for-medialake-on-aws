"""Athena and CloudWatch adapters behind the cross-domain cost reads.

Kept out of the route module so the SQL and the metric arithmetic are testable
without going through the resolver, which is the gap that let the observability
routes return 422 on a real deployment while every unit test passed.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.cold_store import (
    sql_string_literal,
    validate_sql_catalog,
    validate_sql_identifier,
)
from shared_utilities.exceptions import ValidationError

logger = Logger(child=True)

_TERMINAL_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
_PRICED = "PRICED"

#: Group-by columns a caller may ask for. An allowlist, because this value is
#: interpolated into SQL — a column name cannot be bound as a parameter.
_GROUPABLE = {"domain": "domain", "dimension": "dimension"}

#: Hard ceiling on the reported window. An unbounded scan of the cold tier is slow
#: and billed per byte, so a dashboard must not be able to ask for all of history
#: by omitting a bound.
_MAX_WINDOW_DAYS = 366


class CostQueryError(RuntimeError):
    """An INFRASTRUCTURE fault: the query could not be run or did not succeed.

    Deliberately distinct from :class:`ValidationError`. A caller who asked for an
    unbounded window or an unknown group-by made a 400-class mistake and should be
    told so; a failed Athena execution or a missing publisher configuration is a
    500-class fault that no change to the request would fix. Raising one type for
    both meant a bad query string returned an unhandled 500, which tells the caller
    nothing actionable — observed on a live invocation.
    """


@dataclass
class ConformedCostQuery:
    """Deduplicated cost across every publishing domain.

    Mirrors the conformed saved query the CostAnalytics construct installs — same
    publisher list, same ``(fact_id, dimension)`` deduplication — because the two
    must not be able to answer "what did we spend" differently.
    """

    catalog: str
    databases: list[str]
    table: str
    workgroup: str
    client: Any = None
    timeout_s: float = 55.0
    poll_interval_s: float = 1.0
    _validated: bool = field(default=False, init=False, repr=False)

    def _validate(self) -> None:
        if self._validated:
            return
        if not self.databases:
            raise CostQueryError(
                "no cost publishers are configured; a query over none would return "
                "zero rows and read as 'nothing was spent'"
            )
        if not self.workgroup:
            raise CostQueryError("no Athena workgroup is configured for cost reads")
        validate_sql_catalog(self.catalog)
        for database in self.databases:
            validate_sql_identifier(database, "database")
        validate_sql_identifier(self.table, "table")
        object.__setattr__(self, "_validated", True)

    def breakdown(
        self, *, tenant_id: str, start: str, end: str, group_by: str = "domain"
    ) -> dict[str, Any]:
        """Total spend for one tenant over a bounded window, grouped.

        Tenant scoping is a bound PARAMETER on every union branch, never string
        interpolation: this is the one query in the platform that can see every
        domain's cost data, so a tenant predicate that could be escaped would be a
        cross-tenant disclosure rather than a bug.
        """
        self._validate()
        if not tenant_id:
            # Athena rejects a zero-length ExecutionParameters value ("valid min
            # length: 1"), so an empty tenant reaches _query and comes back as a
            # 500 that no request change would fix. Same rule the cold store
            # already enforces on its key columns, and the same treatment
            # _validate gives missing configuration.
            raise ValidationError("tenant_id is required for a cost read", field="tenant_id")
        column = _GROUPABLE.get(group_by)
        if column is None:
            raise ValidationError(
                f"groupBy must be one of {', '.join(sorted(_GROUPABLE))}, got {group_by!r}",
                field="groupBy",
            )
        window_start, window_end = _resolve_window(start, end)

        # Interpolated as validated SQL literals, NOT bound as parameters.
        #
        # An Athena `?` is not a bound value: the parameter text is substituted and
        # evaluated as an expression, so the bound `2026-07-15` became the integer
        # 2004 (2026 - 7 - 15). `occurred_at >= '2004'` is then true for every row
        # and `occurred_at < '2004'` false for every row, so this query returned
        # ZERO rows for every window and the page reported $0 with a 200 — the
        # "nothing was spent" reading that the whole module is written to avoid.
        # See `sql_string_literal` for the measurements.
        #
        # Safe to interpolate because both values are checked twice: `_resolve_window`
        # returns `date.isoformat()`, so they are structurally YYYY-MM-DD and cannot
        # carry a quote, and `sql_string_literal` validates and quotes on top.
        # `tenant_id` gets the same treatment rather than staying a parameter — this
        # is the one query that can see every domain's cost data, and it must not
        # rest on a mechanism that evaluates its input.
        sql = self._sql(
            column,
            tenant_literal=sql_string_literal(tenant_id, "tenant_id"),
            start_literal=sql_string_literal(window_start, "from"),
            end_literal=sql_string_literal(window_end, "to"),
        )
        rows = self._query(sql, [])

        groups: list[dict[str, Any]] = []
        total = Decimal(0)
        priced_facts = 0
        unpriced_facts = 0
        for row in rows:
            label, amount_raw, priced_raw, unpriced_raw = (list(row) + [None] * 4)[:4]
            amount = _as_decimal(amount_raw)
            total += amount
            priced = _as_int(priced_raw)
            unpriced = _as_int(unpriced_raw)
            priced_facts += priced
            unpriced_facts += unpriced
            groups.append(
                {
                    "label": label or "unknown",
                    "amount": format(amount, "f"),
                    "pricedFacts": priced,
                    "unpricedFacts": unpriced,
                }
            )

        return {
            "groupBy": group_by,
            "from": window_start,
            "to": window_end,
            "currency": "USD",
            "total": format(total, "f"),
            "pricedFacts": priced_facts,
            # Surfaced next to the total, not hidden: consumption that could not be
            # priced makes the total legitimately lower than the bill, and without
            # this count that shortfall looks like a mystery.
            "unpricedFacts": unpriced_facts,
            "groups": groups,
            "publishers": list(self.databases),
        }

    def _sql(
        self, column: str, *, tenant_literal: str, start_literal: str, end_literal: str
    ) -> str:
        """One UNION ALL branch per publisher, deduplicated, then aggregated.

        ``UNION ALL`` and never plain ``UNION``: the latter deduplicates on the
        whole row, silently merging two distinct facts that happen to hold
        identical values, which is not the deduplication this contract specifies.

        The three predicate values arrive as ALREADY-VALIDATED SQL literals from
        :func:`sql_string_literal`. They are not parameters, and the reason is
        recorded at the call site: an Athena ``?`` is evaluated as an expression,
        which turned every date bound into an integer and this query into a
        permanent ``$0``.
        """
        branches = "\n    UNION ALL\n".join(
            f"    SELECT '{database}' AS domain, fact_id, dimension, amount, cost_status\n"
            f'    FROM "{self.catalog}"."{database}"."{self.table}"\n'
            f"    WHERE tenant_id = {tenant_literal}\n"
            f"      AND occurred_at >= {start_literal}\n"
            f"      AND occurred_at < {end_literal}"
            for database in self.databases
        )
        return (
            f"WITH published AS (\n{branches}\n),\n"
            "ranked AS (\n"
            f"    SELECT domain, dimension, amount, cost_status,\n"
            "           row_number() OVER (\n"
            "               PARTITION BY fact_id, dimension ORDER BY domain\n"
            "           ) AS dedup_rank\n"
            "    FROM published\n"
            "),\n"
            "deduped AS (\n"
            "    SELECT domain, dimension, amount, cost_status FROM ranked WHERE dedup_rank = 1\n"
            ")\n"
            f"SELECT {column} AS label, "
            f"CAST(COALESCE(SUM(CASE WHEN cost_status = '{_PRICED}' THEN amount END), 0) "
            "AS VARCHAR) AS amount, "
            f"COUNT_IF(cost_status = '{_PRICED}') AS priced, "
            f"COUNT_IF(cost_status <> '{_PRICED}') AS unpriced "
            f"FROM deduped GROUP BY {column} ORDER BY 2 DESC"
        )

    def _query(self, sql: str, parameters: list[str]) -> list[list[str | None]]:
        client = self._athena()
        # Omitted entirely when empty: Athena rejects a zero-length
        # ExecutionParameters ("valid min length: 1"), so passing [] is a
        # ParamValidationError rather than "no parameters".
        request: dict[str, Any] = {"QueryString": sql, "WorkGroup": self.workgroup}
        if parameters:
            request["ExecutionParameters"] = parameters
        try:
            started = client.start_query_execution(**request)
        except Exception as exc:  # noqa: BLE001 — surfaced to the caller as 5xx
            raise CostQueryError(f"could not start the cost query: {exc}") from exc

        execution_id = started["QueryExecutionId"]
        deadline = time.monotonic() + self.timeout_s
        while True:
            status = client.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"][
                "Status"
            ]
            state = status["State"]
            if state in _TERMINAL_STATES:
                break
            if time.monotonic() >= deadline:
                raise CostQueryError(
                    f"cost query {execution_id} still {state} after {self.timeout_s}s"
                )
            time.sleep(self.poll_interval_s)

        if state != "SUCCEEDED":
            raise CostQueryError(
                f"cost query {execution_id} ended {state}: "
                f"{status.get('StateChangeReason') or 'no reason given'}"
            )

        # Paginated. Athena returns at most 1000 rows per page, and a groupBy
        # with more distinct values than that would otherwise report a PARTIAL
        # total — which reads as lower spend rather than as an error, the one
        # failure mode this whole reconciliation exists to catch.
        rows: list[list[str | None]] = []
        next_token: str | None = None
        first_page = True
        while True:
            kwargs: dict[str, Any] = {"QueryExecutionId": execution_id}
            if next_token:
                kwargs["NextToken"] = next_token
            results = client.get_query_results(**kwargs)
            page = results.get("ResultSet", {}).get("Rows", [])
            if first_page:
                page = page[1:]  # row 0 is the header, on the first page only
                first_page = False
            rows.extend([cell.get("VarCharValue") for cell in row.get("Data", [])] for row in page)
            next_token = results.get("NextToken")
            if not next_token:
                return rows

    def _athena(self) -> Any:
        if self.client is None:
            import boto3

            self.client = boto3.client("athena")
        return self.client


@dataclass
class ReconciliationReader:
    """The reconciler's latest verdict, read from its published metrics.

    Metrics rather than a table because the reconciler writes nothing — it is a
    read-only auditor, and giving it a store would make it able to alter the
    evidence it reports on.

    Absence is reported as absence. If the reconciler has not run, this returns
    ``status: "no_data"`` rather than zeros, because a drift of 0.0 and "we have
    not checked" are opposite statements and a dashboard must not conflate them.
    """

    namespace: str
    service: str
    client: Any = None
    #: How far back to look for a reconciler run before reporting "no data".
    #:
    #: 24 hours, not 48. The reconciler runs every six hours, so a verdict older
    #: than a day means four consecutive runs were missed — a condition an
    #: operator should see as "not reconciled" rather than have papered over by a
    #: two-day-old figure. A window wider than the schedule turns a stopped
    #: reconciler into a stale number that still looks answered.
    lookback_hours: int = 24

    #: Metric names the reconciler publishes. ``ActionableDrift`` already has the
    #: account/tag scope asymmetry applied, so a reader does not re-derive it.
    METRICS = ("CostDriftRatio", "CostDriftAbsolute", "ActionableDrift", "DataUnavailable")

    def latest(self) -> dict[str, Any]:
        end = datetime.now(UTC)
        start = end - timedelta(hours=self.lookback_hours)
        client = self._cloudwatch()

        runs = self._latest_datapoint(client, "ReconciliationRuns", start, end, "Sum")
        if runs is None:
            return {
                "status": "no_data",
                "lookbackHours": self.lookback_hours,
                # Named explicitly so the UI can say WHY rather than showing an
                # empty card: a reconciler that has never run and one that is
                # broken look identical from the metric alone.
                "reason": "the reconciler has published no runs in the lookback window",
            }

        values: dict[str, float | None] = {}
        for metric in self.METRICS:
            statistic = "Maximum" if metric in ("ActionableDrift", "DataUnavailable") else "Average"
            values[metric] = self._latest_datapoint(client, metric, start, end, statistic)

        unavailable = bool(values.get("DataUnavailable"))
        actionable = bool(values.get("ActionableDrift"))
        if unavailable:
            status = "input_unavailable"
        elif actionable:
            status = "drift"
        else:
            status = "aligned"

        return {
            "status": status,
            "lookbackHours": self.lookback_hours,
            "lastRunAt": self._last_run_at,
            "driftRatio": values.get("CostDriftRatio"),
            "driftAbsolute": values.get("CostDriftAbsolute"),
            "actionable": actionable,
            "inputUnavailable": unavailable,
        }

    # -- internals ---------------------------------------------------------

    _last_run_at: str | None = field(default=None, init=False, repr=False)

    def _latest_datapoint(
        self, client: Any, metric: str, start: datetime, end: datetime, statistic: str
    ) -> float | None:
        try:
            response = client.get_metric_statistics(
                Namespace=self.namespace,
                MetricName=metric,
                # The exact dimension set the reconciler publishes. A dimensionless
                # query matches nothing, which is the same trap the alarms hit.
                Dimensions=[{"Name": "service", "Value": self.service}],
                StartTime=start,
                EndTime=end,
                Period=3600,
                Statistics=[statistic],
            )
        except Exception as exc:  # noqa: BLE001 — a metrics outage is not a drift
            logger.warning(
                "Could not read reconciliation metric",
                extra={"metric": metric, "error": str(exc)},
            )
            return None

        # Datapoints without a Timestamp are dropped rather than sorted. `sorted`
        # on a key that returns None raises TypeError comparing None to a
        # datetime, which would surface as a 500 on the dashboard read for a
        # malformed CloudWatch response — and this reader's whole contract is that
        # missing data reads as missing rather than as a failure.
        points = sorted(
            (p for p in (response.get("Datapoints") or []) if p.get("Timestamp") is not None),
            key=lambda p: p["Timestamp"],
            reverse=True,
        )
        if not points:
            return None
        if metric == "ReconciliationRuns":
            timestamp = points[0].get("Timestamp")
            object.__setattr__(self, "_last_run_at", timestamp.isoformat() if timestamp else None)
        return float(points[0].get(statistic, 0.0))

    def _cloudwatch(self) -> Any:
        if self.client is None:
            import boto3

            self.client = boto3.client("cloudwatch")
        return self.client


def _resolve_window(start: str, end: str) -> tuple[str, str]:
    """Validate and bound the requested window.

    Both bounds are required. Defaulting an omitted bound to "all of history"
    turns a dashboard load into an unbounded, billed scan of the cold tier.
    """
    if not start or not end:
        raise ValidationError(
            "both 'from' and 'to' are required (ISO dates, 'to' exclusive)", field="from"
        )
    try:
        start_date = datetime.fromisoformat(start).date()
        end_date = datetime.fromisoformat(end).date()
    except ValueError as exc:
        raise ValidationError(f"'from' and 'to' must be ISO dates: {exc}", field="from") from exc
    if end_date <= start_date:
        raise ValidationError("'to' must be after 'from' (the range is half-open)", field="to")
    if (end_date - start_date).days > _MAX_WINDOW_DAYS:
        raise ValidationError(
            f"window exceeds {_MAX_WINDOW_DAYS} days; narrow the range rather than "
            "scanning the whole cold tier",
            field="from",
        )
    return start_date.isoformat(), end_date.isoformat()


def _as_decimal(value: str | None) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return Decimal(0)


def _as_int(value: str | None) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def cost_query_from_env() -> ConformedCostQuery:
    """Build the conformed query from configuration."""
    return ConformedCostQuery(
        catalog=os.environ.get("COST_CATALOG", ""),
        databases=[d.strip() for d in os.environ.get("COST_DATABASES", "").split(",") if d.strip()],
        table=os.environ.get("COST_TABLE", "cost_facts"),
        workgroup=os.environ.get("COST_WORKGROUP", ""),
    )
