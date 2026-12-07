"""Agent Fabric — pricing worker, pure decision.

The hourly worker refreshes the price projection from the models pricing API. For each unpriced cost
fact it decides one of three actions:

* **price** — the current rates now cover the fact's provider model; price it and
  mark it priced (scope: the model that actually answered);
* **retry** — still no rate, and the fact is younger than ``retention_days``;
  leave it unpriced for the next hourly run;
* **price_unavailable** — still no rate ``retention_days`` after it occurred; mark
  it ``price-unavailable``, stop retrying, and let the handler fire the alarm
  metric.

The pricing itself comes from the injected ``PricingClient``; this decision
only chooses the action from the fact, the priced result and the clock. Pure, no
boto3.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

#: An unpriced fact is given up on this many days after it occurred.
DEFAULT_RETENTION_DAYS = 7


@dataclass
class RepriceDecision:
    """What to do with one unpriced fact this run."""

    action: str  # "price" | "retry" | "price_unavailable"
    cost: Decimal | None = None
    currency: str | None = None
    rate_version: str | None = None


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def decide_reprice(
    fact: dict[str, Any],
    *,
    priced: dict[str, Any] | None,
    now: str,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> RepriceDecision:
    """Decide what to do with one unpriced cost fact.

    ``priced`` is the ``PricingClient.price_call`` result for the fact's reported
    provider model (``{cost, currency, rate_version}``), or ``None`` when no rate
    is available. When priced, the fact is priced; otherwise it is retried until
    ``retention_days`` after ``occurred_at``, then marked ``price-unavailable``.
    """
    if priced is not None:
        return RepriceDecision(
            action="price",
            cost=priced.get("cost"),
            currency=priced.get("currency"),
            rate_version=priced.get("rate_version"),
        )
    occurred = _parse(fact["occurred_at"])
    give_up_at = occurred + timedelta(days=retention_days)
    if _parse(now) >= give_up_at:
        return RepriceDecision(action="price_unavailable")
    return RepriceDecision(action="retry")
