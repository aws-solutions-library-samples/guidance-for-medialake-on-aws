"""What we computed spend to be, summed out of the published cold tier.

WHY THE COLD TIER AND NOT THE HOT TABLE
---------------------------------------
The hot DynamoDB table is another domain's operational store, and reading it here
would be exactly the coupling this architecture forbids. The cold Iceberg
namespace is the domain's PUBLISHED export — reading it is reading a contract, and
it is what the conformed cross-domain views already read. It is also the only tier
that can be summed over an arbitrary closed window without a scan.

WHY DEDUPLICATION IS NEEDED HERE TOO
------------------------------------
Within ONE domain it is not: each cold table is written by a MERGE on its natural
key ``(tenant_id, fact_id)``, so a retried archive updates its row in place and a
domain cannot hold the same fact twice.

Across domains it is. Two different domains can describe the same unit of work,
and ``fact_id`` is a deterministic hash of (tenant, unit of work, dimension)
precisely so those collapse to one row. Summing the raw union would double-count
them — and would do it in the one number whose job is to detect miscounting.

So this query applies the SAME ``(fact_id, dimension)`` rule as the conformed
saved query, over the SAME publisher list, which the stack passes to both. That is
what stops the reconciler and the conformed surface from computing two different
answers to "what did we spend".

WHY UNPRICED FACTS ARE COUNTED SEPARATELY
-----------------------------------------
A fact recorded with ``PRICING_UNAVAILABLE`` has a real quantity and no amount:
the work happened, the rate was missing. Those rows contribute nothing to the sum,
so they make our computed total legitimately lower than the bill — and without
knowing they exist, that shortfall looks like a mystery. Returning the count turns
"we are 30% under the bill" into "we are 30% under the bill and 900 facts never got
a rate", which names the fix. It is the difference between an alarm and a
diagnosis.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain.cost_reconciliation import SpendWindow

from shared_utilities.cold_store import (
    sql_string_literal,
    validate_sql_catalog,
    validate_sql_identifier,
)

logger = Logger(child=True)

_TERMINAL_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})

#: Only ``PRICED`` facts carry a trustworthy amount; the others are counted, not
#: summed. Kept here as the query's own contract rather than imported from the
#: shared cost module, because this is SQL text and must match the string that was
#: actually written to the column.
_PRICED = "PRICED"


@dataclass(frozen=True, slots=True)
class ComputedSpend:
    """Our own total for one window, or the explicit absence of one.

    ``amount`` is ``None`` when the query returned no rows — a namespace with no
    data for the window, which is not the same as a window in which nothing was
    spent.
    """

    amount: Decimal | None
    priced_facts: int = 0
    unpriced_facts: int = 0
    reason: str = ""
    #: Currency of ``amount``, read from the facts rather than assumed. The
    #: reconciler compares this total against a bill whose currency is the
    #: account's billing currency, so a total without its unit is what let two
    #: differently-denominated figures be subtracted from each other.
    currency: str = "USD"


class ComputedSpendSource(Protocol):
    """Where our own computed total comes from."""

    def fetch(self, window: SpendWindow) -> ComputedSpend: ...


class AthenaComputedSpend:
    """One aggregate query against a published cost namespace.

    Identifiers cannot be bound as Athena parameters, so catalog, database and
    table are validated on construction and the window is bound as parameters.
    That split is deliberate: the values that vary per call are parameterised, and
    the values that name objects are checked against a strict pattern rather than
    escaped by hand.
    """

    def __init__(
        self,
        *,
        catalog: str,
        databases: list[str],
        table: str,
        workgroup: str,
        client: Any | None = None,
        timeout_s: float = 60.0,
        poll_interval_s: float = 1.0,
    ) -> None:
        if not databases:
            raise ValueError(
                "at least one publisher database is required: querying none would "
                "return no rows and read as 'nothing was spent'"
            )
        for database in databases:
            validate_sql_identifier(database, "database")
        validate_sql_identifier(table, "table")
        # The catalog gets its own rule: the federated S3 Tables catalog is
        # addressed as ``s3tablescatalog/{bucket}``, so the identifier rule — which
        # allows no slash — rejects every real catalog. Found by a live invocation,
        # not by a unit test that used the non-federated ``awsdatacatalog``.
        validate_sql_catalog(catalog)
        self._catalog = catalog
        self._databases = list(databases)
        self._table = table
        self._workgroup = workgroup
        self._client = client
        self._timeout_s = timeout_s
        self._poll_interval_s = poll_interval_s

    def fetch(self, window: SpendWindow) -> ComputedSpend:
        start, end = window.as_iso()
        try:
            rows = self._query(self._sql(start, end), [])
        except Exception as exc:
            # Same reasoning as the billed side: a query fault is operational and
            # must not be laundered into a drift number.
            logger.warning(
                "Computed-spend query failed",
                extra={"error": str(exc), "window_start": start, "window_end": end},
            )
            return ComputedSpend(None, reason=f"athena error: {exc}")

        if not rows:
            return ComputedSpend(None, reason="no result row")
        return self._parse(rows[0])

    # -- internals ---------------------------------------------------------

    def _sql(self, start: str, end: str) -> str:
        """Sum priced amounts and count both kinds of fact, over deduplicated rows.

        ``occurred_at`` is a varchar ISO-8601 timestamp, and the window filter is a
        half-open string range. That works because ISO-8601 sorts
        lexicographically when the offset is uniform, which the shared cost module
        guarantees by writing UTC. The end bound is exclusive, so a fact at exactly
        midnight belongs to the next window and is never counted twice.

        The bounds are INTERPOLATED as validated SQL literals, not bound as
        parameters. An Athena ``?`` is not a bound value: the parameter text is
        substituted and evaluated as an expression, so a ``YYYY-MM-DD`` bound became
        an integer (``2026-07-15`` -> ``2004``). Every row then satisfied
        ``occurred_at >= '2004'`` and none satisfied ``occurred_at < '2004'``, so
        this query returned no rows for every window — the reconciler read that as
        ``COMPUTED_DATA_MISSING`` and reported "one side had no data" on every run,
        which is exactly how the defect stayed invisible: it looks like a
        configuration gap, not a wrong number. See ``sql_string_literal``.

        ``SpendWindow.as_iso`` produces ``date.isoformat()``, so both values are
        structurally ``YYYY-MM-DD`` and cannot carry a quote; ``sql_string_literal``
        validates and quotes them regardless.

        The window filter is applied INSIDE the union branches rather than after
        the dedup, so each branch prunes before the window function runs and the
        engine never ranks rows it is going to discard.
        """
        start_literal = sql_string_literal(start, "window_start")
        end_literal = sql_string_literal(end, "window_end")
        branches = "\n    UNION ALL\n".join(
            f"    SELECT '{database}' AS domain, fact_id, dimension, amount, cost_status, currency\n"
            f'    FROM "{self._catalog}"."{database}"."{self._table}"\n'
            f"    WHERE occurred_at >= {start_literal} AND occurred_at < {end_literal}"
            for database in self._databases
        )
        return (
            f"WITH published AS (\n{branches}\n),\n"
            "ranked AS (\n"
            "    SELECT amount, cost_status, currency,\n"
            "           row_number() OVER (\n"
            "               PARTITION BY fact_id, dimension ORDER BY domain\n"
            "           ) AS dedup_rank\n"
            "    FROM published\n"
            "),\n"
            "deduped AS (SELECT amount, cost_status, currency FROM ranked WHERE dedup_rank = 1)\n"
            "SELECT "
            f"CAST(SUM(CASE WHEN cost_status = '{_PRICED}' THEN amount END) AS VARCHAR) "
            "AS total, "
            f"COUNT_IF(cost_status = '{_PRICED}') AS priced, "
            # The COMPLEMENT of priced, not `cost_status <> PRICED`. The cold
            # column is nullable by construction, and for a NULL status that
            # predicate evaluates to NULL rather than true — COUNT_IF ignores it,
            # so the row would be counted in NEITHER column while also
            # contributing nothing to the sum. It would vanish from the very
            # counts that exist to name the shortfall explaining the drift.
            f"COUNT(*) - COUNT_IF(cost_status = '{_PRICED}') AS unpriced, "
            # The currency of the sum, read from the data rather than assumed.
            # MIN/MAX rather than COUNT(DISTINCT ...): two bounds are enough to
            # detect a second currency, and a row-level DISTINCT anywhere in this
            # query would contradict the dedup invariant above — the cold tier
            # MERGEs on the natural key, so duplicate rows cannot exist and a
            # DISTINCT would hide it if they ever did.
            f"MIN(CASE WHEN cost_status = '{_PRICED}' THEN currency END) AS currency_min, "
            f"MAX(CASE WHEN cost_status = '{_PRICED}' THEN currency END) AS currency_max "
            "FROM deduped"
        )

    def _parse(self, row: list[str | None]) -> ComputedSpend:
        total_raw, priced_raw, unpriced_raw, currency_min, currency_max = (
            row + [None, None, None, None, None]
        )[:5]
        priced = _as_int(priced_raw)
        unpriced = _as_int(unpriced_raw)
        currency = (currency_min or "USD").strip() or "USD"

        # Two different bounds means the SUM above added amounts that are not on
        # the same scale. Refused rather than reported: the reconciler would
        # otherwise compare a meaningless total against the bill and publish the
        # difference as drift.
        if currency_min and currency_max and currency_min.strip() != currency_max.strip():
            return ComputedSpend(
                None,
                priced_facts=priced,
                unpriced_facts=unpriced,
                currency=currency,
                reason=(
                    f"priced facts in this window carry more than one currency "
                    f"({currency_min} and {currency_max}); a single total would blend them"
                ),
            )

        if total_raw is None:
            # SUM over no matching rows is NULL. If there were no facts at all the
            # window has no data; if there were facts but every one was unpriced,
            # the honest computed total is zero with a stated reason.
            if priced == 0 and unpriced == 0:
                return ComputedSpend(None, reason="no facts in window", currency=currency)
            return ComputedSpend(
                Decimal(0),
                priced_facts=priced,
                unpriced_facts=unpriced,
                currency=currency,
                reason="every fact in the window was unpriced",
            )
        try:
            amount = Decimal(str(total_raw))
        except InvalidOperation:
            return ComputedSpend(None, reason=f"unparseable total {total_raw!r}", currency=currency)
        return ComputedSpend(
            amount, priced_facts=priced, unpriced_facts=unpriced, currency=currency
        )

    def _query(self, sql: str, parameters: list[str]) -> list[list[str | None]]:
        client = self._athena()
        # Omitted entirely when empty: Athena rejects a zero-length
        # ExecutionParameters ("valid min length: 1"), so passing [] is a
        # ParamValidationError rather than "no parameters".
        request: dict[str, Any] = {"QueryString": sql, "WorkGroup": self._workgroup}
        if parameters:
            request["ExecutionParameters"] = parameters
        started = client.start_query_execution(**request)
        execution_id = started["QueryExecutionId"]
        deadline = time.monotonic() + self._timeout_s
        while True:
            status = client.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"][
                "Status"
            ]
            state = status["State"]
            if state in _TERMINAL_STATES:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f"query {execution_id} still {state} after {self._timeout_s}s")
            time.sleep(self._poll_interval_s)

        if state != "SUCCEEDED":
            raise RuntimeError(
                f"query {execution_id} ended {state}: "
                f"{status.get('StateChangeReason') or 'no reason given'}"
            )

        results = client.get_query_results(QueryExecutionId=execution_id)
        # Row 0 is the header. An aggregate always returns exactly one data row.
        rows = results.get("ResultSet", {}).get("Rows", [])[1:]
        return [[cell.get("VarCharValue") for cell in row.get("Data", [])] for row in rows]

    def _athena(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("athena")
        return self._client


def _as_int(value: str | None) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def computed_spend_source_from_env() -> AthenaComputedSpend:
    """Build the source from configuration.

    ``COST_DATABASES`` is a comma-separated publisher list, populated from the SAME
    list the conformed saved query is generated from, so the two cannot disagree
    about which namespaces count as spend.
    """
    databases = [d.strip() for d in os.environ["COST_DATABASES"].split(",") if d.strip()]
    return AthenaComputedSpend(
        catalog=os.environ["COST_CATALOG"],
        databases=databases,
        table=os.environ["COST_TABLE"],
        workgroup=os.environ["COST_WORKGROUP"],
    )
