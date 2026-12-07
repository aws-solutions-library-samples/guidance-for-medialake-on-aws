"""Agents-owned cost-fact store — the hot tier for agent spend.

WHY THE AGENTS DOMAIN OWNS THIS
-------------------------------
Each domain records the cost of what IT consumed, into ITS OWN store. No service
writes another service's table; cross-domain totals are produced downstream by
querying each domain's PUBLISHED Iceberg export, never by reading another
domain's operational store.

So agent spend lands here, in the agents table, as ``COSTFACT#`` items alongside
the ``AGENT#`` / ``INV#`` items this domain already owns. That is single-table
design, not a new stateful resource: the table already carries Streams with
NEW_AND_OLD_IMAGES, which is exactly what the archiver needs to move an expired
fact to the cold tier.

WHAT IS DELIBERATELY NOT HERE
-----------------------------
Pricing. Rates come from the Models domain over its rates API and are applied by
``shared_utilities.cost``, so the formula exists once for the whole platform. This
module only persists what that produced.

TTL AND THE ORDER THAT MATTERS
------------------------------
Facts carry a TTL (``COST_FACT_TTL_DAYS``, configured per environment). Expiry is
NOT deletion of the record: the archiver consumes the Streams ``REMOVE``, writes
the row to the cold tier, and only then drops the warm copy. The hot window
exists for the live UI, not as the system of record.
"""

from __future__ import annotations

import os
import time
from decimal import Decimal
from typing import Any

from boto3.dynamodb.conditions import Key

from shared_utilities.cost import CostFact, CostStatus

__all__ = [
    "CostFactsRepository",
    "cost_fact_gsi2_sk",
    "cost_fact_sk",
    "cost_fact_upper_bound",
    "summarize",
]

_TABLE_ENV = "AGENTS_TABLE_NAME"
_TTL_DAYS_ENV = "COST_FACT_TTL_DAYS"
_DEFAULT_TTL_DAYS = 7

#: Sort-key prefix.
COST_FACT_PREFIX = "COSTFACT#"


def cost_fact_sk(fact_id: str) -> str:
    """``COSTFACT#{fact_id}`` — the base-table key, idempotent by construction.

    Deliberately does NOT include ``occurred_at``. The timestamp is generated per
    attempt, so embedding it here would give a retried turn a different key and
    the ``attribute_not_exists`` condition would never fire — every redelivery
    would insert another row and double-count the money. The natural key is
    ``(tenant_id, fact_id)``, which is also exactly the cold-tier MERGE key.
    """
    return f"{COST_FACT_PREFIX}{fact_id}"


def cost_fact_upper_bound(end: str) -> str:
    """Inclusive upper bound for a period query, for a date OR a full timestamp.

    ``cost_fact_gsi2_sk(end, "\uffff")`` looks like it does this and does not: it
    puts the sentinel AFTER the separator, giving ``COSTFACT#{end}#\uffff``. A
    stored key is ``COSTFACT#2026-08-14T10:00:00+00:00#{fact_id}``, so for a
    date-only ``end`` of ``2026-08-14`` the comparison lands on ``T`` (0x54)
    against ``#`` (0x23) and every fact from that day sorts ABOVE the bound —
    silently excluded, while the response still echoes the range as if it applied.

    Appending the sentinel directly to ``end`` sorts after any character that can
    follow it, so both a date and a timestamp include everything up to and
    including that instant or day.
    """
    return f"{COST_FACT_PREFIX}{end}\uffff"


def cost_fact_gsi2_sk(occurred_at: str, fact_id: str) -> str:
    """``COSTFACT#{occurred_at}#{fact_id}`` — time-ordered, for agent queries.

    Ordering lives on the index rather than the base table so a period scan stays
    a range query while the base key remains idempotent.
    """
    return f"{COST_FACT_PREFIX}{occurred_at}#{fact_id}"


class CostFactsRepository:
    """Reads and writes agent cost facts.

    Args:
        table_name: Agents table. Defaults to ``AGENTS_TABLE_NAME``.
        ttl_days: Hot-tier lifetime. Defaults to ``COST_FACT_TTL_DAYS``, which
            infra sets from the ``cost_retention`` config block so dev can keep
            days where production keeps months.
        table: Injectable DynamoDB Table resource, for tests.
    """

    def __init__(
        self,
        table_name: str | None = None,
        *,
        ttl_days: int | None = None,
        table: Any = None,
    ) -> None:
        self._table_name = table_name or os.environ.get(_TABLE_ENV, "")
        self._ttl_days = ttl_days if ttl_days is not None else _configured_ttl_days()
        self._table = table if table is not None else self._default_table()

    def _default_table(self) -> Any:
        if not self._table_name:
            raise ValueError(f"{_TABLE_ENV} is not configured; cannot record cost facts")
        from infra import dynamo

        return dynamo.table(self._table_name)

    # -- writes ------------------------------------------------------------

    def put_fact(self, fact: CostFact, *, agent_id: str = "") -> bool:
        """Persist one fact, idempotently on its deterministic ``fact_id``.

        Returns ``True`` when the fact was written and ``False`` when an
        identical one already existed. The condition matters because delivery is
        at-least-once everywhere in this path: without it a retried turn would be
        billed twice, and double-counted money is worse than a missing metric.
        """
        item = fact.to_item()
        item.update(
            {
                "PK": f"TENANT#{fact.tenant_id}",
                "SK": cost_fact_sk(fact.fact_id),
                "entityType": "CostFact",
                "ttl": int(time.time()) + self._ttl_days * 86_400,
            }
        )
        resolved_agent_id = agent_id or fact.caller_context.get("agent_id", "")
        if resolved_agent_id:
            # GSI2 is the agent-scoped index this domain already uses for INV#
            # items, so per-agent cost is a query rather than a scan.
            item["GSI2PK"] = f"TENANT#{fact.tenant_id}#AGENT#{resolved_agent_id}"
            item["GSI2SK"] = cost_fact_gsi2_sk(fact.occurred_at, fact.fact_id)
            item["agent_id"] = resolved_agent_id

        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(SK)",
            )
        except Exception as exc:  # noqa: BLE001 - narrowed below
            if _is_conditional_check_failure(exc):
                return False
            raise
        # A fact without a trusted price (PRICING_UNAVAILABLE or
        # RATE_STALE — anything but PRICED) gets a due pointer in the platform
        # ``FABRIC#DUE#UNPRICED`` partition, keyed {occurredAt}#{tenant}#{factId},
        # so the hourly pricing worker finds it with a Query rather than a scan.
        # The pointer is removed once the fact is priced or price-unavailable
        # (see ``clear_unpriced_pointer``). Written here, where the fact is
        # written, so an unpriced fact and its pointer are created together.
        if fact.status is not CostStatus.PRICED:
            self._put_unpriced_pointer(fact.tenant_id, fact.fact_id, fact.occurred_at)
        return True

    #: The platform partition and key for the unpriced-cost-fact due pointer.
    _UNPRICED_DUE_PK = "FABRIC#DUE#UNPRICED"

    @staticmethod
    def _unpriced_due_sk(occurred_at: str, tenant_id: str, fact_id: str) -> str:
        return f"{occurred_at}#{tenant_id}#{fact_id}"

    def _put_unpriced_pointer(self, tenant_id: str, fact_id: str, occurred_at: str) -> None:
        self._table.put_item(
            Item={
                "PK": self._UNPRICED_DUE_PK,
                "SK": self._unpriced_due_sk(occurred_at, tenant_id, fact_id),
                "tenant_id": tenant_id,
                "item_id": fact_id,
                "due_at": occurred_at,
                "record_type": "fabric_due_pointer",
            }
        )

    def clear_unpriced_pointer(self, tenant_id: str, fact_id: str, occurred_at: str) -> None:
        """Remove a fact's unpriced due pointer (it is now priced or unavailable).

        Called by the pricing worker when a fact is priced or marked
        price-unavailable. Idempotent: deleting an absent pointer is a
        no-op, so a redelivered re-price repeats it harmlessly.
        """
        self._table.delete_item(
            Key={
                "PK": self._UNPRICED_DUE_PK,
                "SK": self._unpriced_due_sk(occurred_at, tenant_id, fact_id),
            }
        )

    def record_price(
        self,
        tenant_id: str,
        fact_id: str,
        occurred_at: str,
        *,
        amount: Decimal,
        currency: str,
        rate_version: str | None,
    ) -> bool:
        """Write the price onto an unpriced fact, then drop its due pointer.

        The update is conditional on the fact existing and not being priced yet.
        The pointer is deleted after it, and also when the condition fails, so a
        redelivered or repeated re-price leaves the first price in place and the
        pointer gone. Returns False when the fact was already priced or is gone.
        """
        return self._price_change(
            tenant_id,
            fact_id,
            occurred_at,
            expression=(
                "SET #cost.#amount = :amount, #cost.#currency = :currency, "
                "#cost.#status = :priced, price_status = :ps, rate_ref = :rate"
            ),
            names={"#amount": "amount", "#currency": "currency"},
            values={
                ":amount": amount,
                ":currency": currency,
                ":priced": str(CostStatus.PRICED),
                ":ps": "priced",
                ":rate": {"rate_version": rate_version} if rate_version else None,
            },
        )

    def mark_price_unavailable(self, tenant_id: str, fact_id: str, occurred_at: str) -> bool:
        """Give up pricing a fact, then drop its due pointer.

        The shared ``cost.status`` stays as it was; ``price_status`` records the
        domain's final ``price-unavailable`` (ENT CostFact), which reports count
        apart from facts still waiting for a price.
        """
        return self._price_change(
            tenant_id,
            fact_id,
            occurred_at,
            expression="SET price_status = :ps",
            names={},
            values={":ps": "price-unavailable"},
        )

    def _price_change(
        self,
        tenant_id: str,
        fact_id: str,
        occurred_at: str,
        *,
        expression: str,
        names: dict[str, str],
        values: dict[str, Any],
    ) -> bool:
        from botocore.exceptions import ClientError

        if not tenant_id or not fact_id:
            raise ValueError("a price change needs the fact's tenant and id")
        changed = True
        try:
            self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": cost_fact_sk(fact_id)},
                UpdateExpression=expression,
                ConditionExpression=(
                    "attribute_exists(SK) AND #cost.#status <> :priced_status "
                    "AND (attribute_not_exists(price_status) OR price_status = :unpriced)"
                ),
                ExpressionAttributeNames={"#cost": "cost", "#status": "status", **names},
                ExpressionAttributeValues={
                    **values,
                    ":priced_status": str(CostStatus.PRICED),
                    ":unpriced": "unpriced",
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            changed = False
        self.clear_unpriced_pointer(tenant_id, fact_id, occurred_at)
        return changed

    def due_unpriced(self, *, now: str = "", limit: int = 500) -> list[dict[str, Any]]:
        """The unpriced-fact due pointers, oldest first, for the worker.

        One Query on ``FABRIC#DUE#UNPRICED``. ``now`` is accepted for parity with
        the other due reads but every unpriced pointer is a candidate (a fact is
        re-priceable as soon as it is written), so an empty ``now`` returns the
        whole bounded page; a non-empty ``now`` bounds ``SK <= {now}``. Never a
        scan — the partition is a fixed platform key.
        """
        from boto3.dynamodb.conditions import Key

        condition = Key("PK").eq(self._UNPRICED_DUE_PK)
        if now:
            condition = condition & Key("SK").lte(f"{now}\uffff")
        resp = self._table.query(KeyConditionExpression=condition, Limit=limit)
        return list(resp.get("Items", []))

    # -- reads -------------------------------------------------------------

    def get_facts(self, tenant_id: str, fact_ids: list[str]) -> list[dict[str, Any]]:
        """Fetch specific facts by id.

        Used to answer "what did this run cost" from the ledger itself rather than
        from a number reported alongside it. Point reads on the base key
        (``COSTFACT#{fact_id}``), so this costs one read per fact and cannot
        accidentally scan.

        Missing ids are skipped rather than raising: a fact whose write failed is
        exactly the drift the caller wants to observe, not an error that hides it.
        """
        found: list[dict[str, Any]] = []
        for fact_id in fact_ids:
            resp = self._table.get_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": cost_fact_sk(fact_id)}
            )
            item = resp.get("Item")
            if item:
                found.append(item)
        return found

    def list_agent_facts(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        start: str = "",
        end: str = "",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Facts for one agent, newest first, optionally bounded by period.

        Only the hot window is visible here. A caller needing longer history
        reads the warm tier (search) or the conformed cold views — which is why
        the response from the cost route says which window it covers rather than
        implying it is complete.
        """
        condition = Key("GSI2PK").eq(f"TENANT#{tenant_id}#AGENT#{agent_id}")
        if start and end:
            condition = condition & Key("GSI2SK").between(
                cost_fact_gsi2_sk(start, ""), cost_fact_upper_bound(end)
            )
        elif start:
            condition = condition & Key("GSI2SK").gte(cost_fact_gsi2_sk(start, ""))
        elif end:
            condition = condition & Key("GSI2SK").lte(cost_fact_upper_bound(end))
        else:
            condition = condition & Key("GSI2SK").begins_with(COST_FACT_PREFIX)

        response = self._table.query(
            IndexName="GSI2",
            KeyConditionExpression=condition,
            ScanIndexForward=False,
            Limit=limit,
        )
        return list(response.get("Items", []))

    def list_tenant_facts(
        self,
        tenant_id: str,
        *,
        start: str = "",
        end: str = "",
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        """Every agent's facts for one tenant, for the domain-wide rollup.

        Reads the BASE table rather than GSI2. GSI2 is partitioned
        ``TENANT#{t}#AGENT#{a}``, so a cross-agent view over it would be one query
        per agent — an N+1 that grows with the agent count and silently reports
        less as more agents are added. The base table is partitioned by tenant
        alone with ``COSTFACT#`` sort keys, so the same question is one query.

        The trade is that the base sort key is the fact id, not the timestamp, so a
        period filter is applied as a predicate over the returned page rather than
        as a key condition. That is acceptable here and not in the per-agent read:
        the hot window is TTL-bounded, and this is an operator rollup rather than
        a request-path read. ``limit`` bounds the work regardless; a tenant beyond
        it gets a partial rollup, which is why the route reports the fact count it
        actually summed.
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
            & Key("SK").begins_with(COST_FACT_PREFIX),
            "Limit": limit,
        }
        response = self._table.query(**kwargs)
        items = list(response.get("Items", []))

        if not (start or end):
            return items
        # occurred_at is an ISO-8601 string, so lexical comparison is chronological.
        return [
            item
            for item in items
            if (not start or str(item.get("occurred_at", "")) >= start)
            and (not end or str(item.get("occurred_at", "")) <= end)
        ]


def summarize(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """Total cost per dimension, plus what could not be priced.

    ``unpriced`` is reported separately and never folded into the total: summing
    an unpriceable fact as zero would report a discount that did not happen. A
    caller can then show "N invocations, cost unknown" instead of implying they
    were free.

    MIXED CURRENCIES ARE REFUSED, NOT SILENTLY BLENDED. An earlier version took
    the currency of whichever priced fact happened to come last and summed every
    amount under it, so 3 USD plus 2 EUR reported "5 EUR" — a number that is
    wrong in a way no reader could detect. Adding amounts in different currencies
    requires an exchange rate on a date, which this domain does not have and must
    not invent. Facts in a second currency are therefore counted as
    ``unpriced`` and named in ``currencyConflicts``, so the total stays true for
    the currency it claims and the discrepancy is visible rather than absorbed.

    The first priced fact sets the currency. Everything is USD today, so this is a
    guard rather than a live code path.
    """
    by_dimension: dict[str, dict[str, Any]] = {}
    total = Decimal(0)
    currency = ""
    unpriced = 0
    conflicts: set[str] = set()

    for fact in facts:
        dimension = str(fact.get("dimension", "unknown"))
        cost = fact.get("cost") or {}
        status = str(cost.get("status", ""))
        bucket = by_dimension.setdefault(
            dimension, {"count": 0, "amount": Decimal(0), "unpriced": 0}
        )
        bucket["count"] += 1

        if status != "PRICED" or cost.get("amount") is None:
            bucket["unpriced"] += 1
            unpriced += 1
            continue

        fact_currency = str(cost.get("currency") or "USD")
        if not currency:
            currency = fact_currency
        elif fact_currency != currency:
            # Cannot be added without an FX rate. Counted, named, not summed.
            conflicts.add(fact_currency)
            bucket["unpriced"] += 1
            unpriced += 1
            continue

        amount = cost["amount"]
        amount = amount if isinstance(amount, Decimal) else Decimal(str(amount))
        bucket["amount"] += amount
        total += amount

    return {
        "total": total,
        "currency": currency or "USD",
        "factCount": len(facts),
        "unpricedCount": unpriced,
        "byDimension": by_dimension,
        # Empty in every normal deployment. Non-empty means someone must decide
        # how this tenant's spend should be presented across currencies.
        "currencyConflicts": sorted(conflicts),
    }


def _configured_ttl_days() -> int:
    raw = os.environ.get(_TTL_DAYS_ENV, "")
    try:
        days = int(raw)
    except ValueError:
        return _DEFAULT_TTL_DAYS
    return days if days > 0 else _DEFAULT_TTL_DAYS


def _is_conditional_check_failure(exc: Exception) -> bool:
    """True for a DynamoDB conditional-check failure, without importing botocore.

    Checked structurally so this module stays importable in a unit test with no
    AWS SDK client configured.
    """
    code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
    return code == "ConditionalCheckFailedException" or type(exc).__name__ == (
        "ConditionalCheckFailedException"
    )
