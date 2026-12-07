"""Cost pricing and reports.

Pure domain logic over a run's usage records and a models-service rate table.
:func:`price_usage` turns each usage entry into a :class:`CostFact`,
priced with the rate of the ``provider_model_id`` it reports, whatever the
profile's current status; with no rate — or an empty rate table — the
fact is stored unpriced. :func:`summarize_cost_facts` builds a
:class:`CostReport`: totals and per-agent/per-model figures summed from priced
facts, with unpriced and price-unavailable counts, and never blending currencies.

The clock and id minting are injected; rates are passed in by the caller (the
RunService cost ledger, which reads them through the cached client). There
is no boto3.

``PriceStatus`` and ``CostFact`` are re-exported from ``domain.models`` so a
caller imports the cost vocabulary from one place.

Pure Python, zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from .models import CostFact, PriceStatus

__all__ = [
    "CostFact",
    "CostReport",
    "PriceStatus",
    "price_usage",
    "summarize_cost_facts",
]

#: Rates are quoted per 1000 tokens (``input_per_1k`` / ``output_per_1k``).
_TOKENS_PER_UNIT = Decimal(1000)


class Clock(Protocol):
    def now_iso(self) -> str: ...


class Ids(Protocol):
    def new_id(self, prefix: str = ...) -> str: ...


def _rate_for(rates: dict[str, Any], provider_model_id: str) -> dict[str, Any] | None:
    rate = rates.get(provider_model_id)
    return rate if isinstance(rate, dict) else None


def price_usage(
    *,
    usage: list[dict[str, Any]],
    rates: dict[str, Any],
    tenant_id: str,
    agent_id: str,
    run_id: str,
    model_profile_id: str,
    clock: Clock,
    ids: Ids,
) -> list[CostFact]:
    """One :class:`CostFact` per usage entry, priced at ingest.

    Each entry is priced by the ``provider_model_id`` it reports. IF the rate
    cannot be read or the model has no rate THEN the fact is stored unpriced —
    never free.
    """
    now = clock.now_iso()
    facts: list[CostFact] = []
    for entry in usage:
        provider_model_id = str(entry.get("provider_model_id", ""))
        input_tokens = int(entry.get("input_tokens", 0) or 0)
        output_tokens = int(entry.get("output_tokens", 0) or 0)
        rate = _rate_for(rates, provider_model_id)

        if rate is None or "input_per_1k" not in rate or "output_per_1k" not in rate:
            cost: Decimal | None = None
            currency: str | None = None
            status = PriceStatus.UNPRICED
            priced_at: str | None = None
        else:
            input_rate = Decimal(str(rate["input_per_1k"]))
            output_rate = Decimal(str(rate["output_per_1k"]))
            cost = (Decimal(input_tokens) / _TOKENS_PER_UNIT) * input_rate + (
                Decimal(output_tokens) / _TOKENS_PER_UNIT
            ) * output_rate
            currency = str(rate.get("currency", "USD"))
            status = PriceStatus.PRICED
            priced_at = now

        facts.append(
            CostFact(
                run_id=run_id,
                fact_id=ids.new_id("fact"),
                tenant_id=tenant_id,
                agent_id=agent_id,
                model_profile_id=model_profile_id,
                provider_model_id=provider_model_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost=cost,
                currency=currency,
                price_status=status,
                occurred_at=now,
                priced_at=priced_at,
            )
        )
    return facts


@dataclass
class CostReport:
    """A cost report for a date range.

    Amounts are never blended across currencies. The report's currency is that of
    the earliest priced fact (USD when there is none); a priced fact in another
    currency is counted in ``unpriced_facts`` and named once in
    ``currency_conflicts`` (sorted), and left out of every figure.
    """

    total: Decimal = Decimal(0)
    currency: str = "USD"
    fact_count: int = 0
    unpriced_facts: int = 0
    price_unavailable_facts: int = 0
    currency_conflicts: list[str] = field(default_factory=list)
    by_agent: dict[str, Decimal] = field(default_factory=dict)
    by_model: dict[str, Decimal] = field(default_factory=dict)


def _amount(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def summarize_cost_facts(facts: list[dict[str, Any]]) -> CostReport:
    """Sum priced facts into a :class:`CostReport`, never blending currencies.

    A fact dict carries ``agent_id``, ``model_profile_id``, ``cost``,
    ``currency`` and ``price_status`` (a :class:`PriceStatus` value). The first
    priced fact in another currency than the report's is counted as unpriced and
    its currency named, never summed.
    """
    report = CostReport()
    report.fact_count = len(facts)
    currency = ""
    conflicts: set[str] = set()

    for fact in facts:
        status = str(fact.get("price_status", ""))
        agent_id = str(fact.get("agent_id", "unknown"))
        model_profile_id = str(fact.get("model_profile_id", "unknown"))

        if status == PriceStatus.PRICE_UNAVAILABLE.value:
            report.price_unavailable_facts += 1
            continue
        if status != PriceStatus.PRICED.value or fact.get("cost") is None:
            report.unpriced_facts += 1
            continue

        fact_currency = str(fact.get("currency") or "USD")
        if not currency:
            currency = fact_currency
        elif fact_currency != currency:
            # Cannot be added without an FX rate. Counted, named, not summed.
            conflicts.add(fact_currency)
            report.unpriced_facts += 1
            continue

        amount = _amount(fact["cost"])
        report.total += amount
        report.by_agent[agent_id] = report.by_agent.get(agent_id, Decimal(0)) + amount
        report.by_model[model_profile_id] = (
            report.by_model.get(model_profile_id, Decimal(0)) + amount
        )

    report.currency = currency or "USD"
    report.currency_conflicts = sorted(conflicts)
    return report
