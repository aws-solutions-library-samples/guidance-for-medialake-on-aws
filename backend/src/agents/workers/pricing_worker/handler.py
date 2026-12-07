"""pricing_worker worker Lambda entry point.

Scheduled hourly. Scans the unpriced cost facts and re-prices them from the
current rates; a fact still unpriced ``RUN... retention_days`` after it
occurred is marked ``price-unavailable`` with a metric/alarm. The
pricing and the scan live in the handler; the per-fact decision is the pure
``decide_reprice``.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # pragma: no cover - the Lambda flat-module context
    from logic import DEFAULT_RETENTION_DAYS, decide_reprice
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import DEFAULT_RETENTION_DAYS, decide_reprice  # type: ignore[no-redef]

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_cost_repo = None
_pricing = None


def _repo():
    """The committed cost-facts repository (hot tier + unpriced due pointers)."""
    global _cost_repo
    if _cost_repo is None:
        from infra.cost_facts_repository import CostFactsRepository

        _cost_repo = CostFactsRepository()
    return _cost_repo


def _pricing_client():
    global _pricing
    if _pricing is None:
        from infra.pricing_client import PricingClient

        _pricing = PricingClient()
    return _pricing


def _unpriced_facts() -> list[dict[str, Any]]:
    """The unpriced cost facts, via the ``FABRIC#DUE#UNPRICED`` due pointers.

    Reads a bounded page of due pointers (one Query, never a scan), then
    loads each pointed-at fact from the hot tier. A pointer whose fact is gone
    (TTL-expired or already archived) is skipped: its pointer is cleared so it is
    not retried forever.
    """
    repo = _repo()
    pointers = repo.due_unpriced()
    if not pointers:
        return []
    facts: list[dict[str, Any]] = []
    for pointer in pointers:
        tenant_id = pointer.get("tenant_id", "")
        fact_id = pointer.get("item_id", "")
        found = repo.get_facts(tenant_id, [fact_id]) if tenant_id and fact_id else []
        if not found:
            # The fact is gone; drop the dangling pointer so we stop retrying it.
            repo.clear_unpriced_pointer(tenant_id, fact_id, pointer.get("due_at", ""))
            continue
        item = found[0]
        quantity = item.get("quantity") or {}
        # The stored shared CostFact keeps the model in resource_id and the
        # tokens in quantity; the decision and read them flat.
        item.setdefault("provider_model_id", item.get("resource_id", ""))
        item.setdefault("input_tokens", quantity.get("input_tokens", 0))
        item.setdefault("output_tokens", quantity.get("output_tokens", 0))
        # Carry the pointer's due_at so the write uses the exact pointer key.
        item["_due_at"] = pointer.get("due_at", "")
        facts.append(item)
    return facts


def _reprice_unpriced() -> None:
    """Re-price each unpriced fact, marking the old ones price-unavailable."""
    from datetime import UTC, datetime

    facts = _unpriced_facts()
    if not facts:
        return
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    priced_count = 0
    unavailable = 0
    for fact in facts:
        priced = _price_fact(fact)
        decision = decide_reprice(
            fact, priced=priced, now=now, retention_days=DEFAULT_RETENTION_DAYS
        )
        if decision.action == "price":
            _write_priced(fact, decision)
            priced_count += 1
        elif decision.action == "price_unavailable":
            _mark_price_unavailable(fact)
            unavailable += 1
        # "retry" leaves the pointer in place for the next hourly run.
    metrics.add_metric(name="CostFactsRepriced", unit=MetricUnit.Count, value=priced_count)
    if unavailable:
        metrics.add_metric(
            name="CostFactsPriceUnavailable", unit=MetricUnit.Count, value=unavailable
        )


def _price_fact(fact: dict[str, Any]) -> dict[str, Any] | None:
    """Price one fact from the models pricing API (``PricingClient.price_call``).

    Returns the ``{cost, currency, rate_version}`` mapping, or ``None`` when no
    rate is available (``decide_reprice`` then retries or gives up).
    """
    return _pricing_client().price_call(
        provider_model_id=fact.get("provider_model_id", ""),
        input_tokens=int(fact.get("input_tokens", 0) or 0),
        output_tokens=int(fact.get("output_tokens", 0) or 0),
        tenant_id=fact.get("tenant_id", ""),
    )


def _write_priced(fact: dict[str, Any], decision: Any) -> None:
    """Write the price onto the fact and drop its due pointer, in one write."""
    _repo().record_price(
        fact.get("tenant_id", ""),
        fact.get("fact_id", ""),
        fact.get("_due_at") or fact.get("occurred_at", ""),
        amount=decision.cost,
        currency=decision.currency or "USD",
        rate_version=decision.rate_version,
    )
    logger.info("Repriced cost fact", extra={"fact_id": fact.get("fact_id")})


def _mark_price_unavailable(fact: dict[str, Any]) -> None:
    """Mark a fact ``price-unavailable`` and clear its due pointer.

    The fact keeps its shared status and gains price_status price-unavailable,
    and the pointer goes in the same write, so it is given up on exactly once;
    the alarm metric is added by the caller.
    """
    _repo().mark_price_unavailable(
        fact.get("tenant_id", ""),
        fact.get("fact_id", ""),
        fact.get("_due_at") or fact.get("occurred_at", ""),
    )
    logger.warning("Cost fact price-unavailable", extra={"fact_id": fact.get("fact_id")})


@background_middleware(logger, tracer, metrics)
def handler(_event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Refresh the price projection from the models pricing API."""
    _reprice_unpriced()
    return {"status": "ok"}
