"""GET /pipelines/executions/{executionId}/cost — per-step cost attribution.

Answers "which step in this run is expensive, and why" by pricing the units each
step reported consuming against a named, versioned price book.

THREE THINGS THIS RESPONSE IS CAREFUL ABOUT, because a cost number that lies is
worse than no cost number:

1. ``priceBookVersion`` is always stamped. A figure with no stated basis cannot
   be reproduced or challenged. Because step rows persist UNITS and pricing
   happens here, a rate correction reprices history visibly instead of silently.

2. ``complete: false`` means at least one metered unit had no known rate, so
   ``totalCostUsd`` is a LOWER BOUND. The unpriced services are listed by name in
   ``unpricedServices`` so the gap is nameable rather than mysterious. An
   unpriced unit is never counted as ``0``.

3. ``metered: false`` means no step reported any units at all — typically a run
   from before metering existed, or one made entirely of non-compute states. That
   is reported distinctly from "metered and it cost nothing", which would be a
   claim about a free run.

The figures are ATTRIBUTION, not a bill: no Savings Plans, no committed-use
discounts, no free tier, no data transfer. See ``domain/price_book.py``.

MODEL SPEND comes from a second authority — the Models Service's own pricing
of each invocation, projected into ``MODELCOST`` ledger rows by
``workers/model_cost_ingest`` — and is never re-derived from step meters here. A
step meter in a model-ledger service (``domain.model_cost.MODEL_LEDGER_SERVICES``)
is shown on its step but excluded from every sum, so one call is never counted
twice. ``totalCostUsd`` is step + model; ``stepCostUsd`` and ``modelCostUsd`` are
each reported so the reader can see which authority a figure came from.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.model_cost import (
    MODEL_LEDGER_SERVICES,
    aggregate_model_costs,
    model_cost_line,
)
from domain.price_book import (
    PRICE_BOOK_REGION,
    PRICE_BOOK_VERSION,
    price_units,
)

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
tracer = Tracer()

_exec_repository: Any = None


def _get_exec_repository() -> Any:
    global _exec_repository  # noqa: PLW0603
    if _exec_repository is None:
        import os

        from infra.repositories import ExecutionRepository

        _exec_repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _exec_repository


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def build_step_cost(step: Any) -> dict[str, Any]:
    """Price one step row.

    ``costUsd`` is ``None`` when the step recorded no units at all — distinct
    from ``0.0``, which would assert the step was free. ``complete`` is False
    when any of its units lacked a rate.

    Meters in a model-ledger service are listed (``ledger: "models"``) but
    contribute to neither ``costUsd`` nor ``complete``: the model ledger is the
    authority for that spend, and an unpriced token meter here is not a gap in
    the price book.
    """
    units = list(step.metered_units or [])
    ledger_units = [
        u for u in units if isinstance(u, dict) and u.get("service") in MODEL_LEDGER_SERVICES
    ]
    own_units = [u for u in units if u not in ledger_units]
    entries, total, complete = price_units(own_units)
    meters = [entry.to_dict() for entry in entries]
    for entry in price_units(ledger_units)[0]:
        meters.append({**entry.to_dict(), "ledger": "models"})
    return {
        "step_name": step.step_name,
        "attempt": step.attempt,
        "status": str(step.status),
        "duration_ms": step.duration_ms,
        # A reused step is metered only for its own brief reuse check, which is
        # exactly the saving the reader should see.
        "reused": bool(step.reused),
        "metered": bool(entries),
        "complete": complete if entries else True,
        "cost_usd": float(total) if entries else None,
        "meters": meters,
    }


def aggregate_costs(step_costs: list[dict[str, Any]]) -> dict[str, Any]:
    """Roll per-step costs up to the execution.

    The total sums only what could be priced. ``complete`` is False if ANY step
    was incomplete, so the caller never presents a lower bound as the answer.
    """
    total = Decimal("0")
    metered = False
    complete = True
    for step in step_costs:
        if step["metered"]:
            metered = True
        if not step["complete"]:
            complete = False
        if step["cost_usd"] is not None:
            total += Decimal(str(step["cost_usd"]))
    return {
        "total_cost_usd": float(total) if metered else None,
        "metered": metered,
        "complete": complete,
    }


def unpriced_services(step_costs: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The distinct service/unit pairs that were metered but had no rate.

    Naming them is what turns "the total might be low" into an actionable gap:
    someone can add the rate to the price book.
    """
    seen: dict[tuple[str, str, str], dict[str, str]] = {}
    for step in step_costs:
        for meter in step["meters"]:
            if meter.get("cost_usd") is not None or meter.get("ledger"):
                # A ledger meter's rate lives in the Models Service, not here.
                continue
            resource = meter.get("resource") or ""
            key = (meter["service"], meter["unit"], resource)
            if key in seen:
                continue
            entry = {"service": meter["service"], "unit": meter["unit"]}
            if resource:
                entry["resource"] = resource
            seen[key] = entry
    return sorted(seen.values(), key=lambda item: (item["service"], item["unit"]))


def top_contributors(step_costs: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
    """The costliest steps, descending. The point of the whole surface."""
    priced = [step for step in step_costs if step["cost_usd"]]
    priced.sort(key=lambda step: step["cost_usd"], reverse=True)
    return [
        {"step_name": step["step_name"], "attempt": step["attempt"], "cost_usd": step["cost_usd"]}
        for step in priced[:limit]
    ]


def combine_rollups(step_rollup: dict[str, Any], model_rollup: dict[str, Any]) -> dict[str, Any]:
    """Join the two authorities into one execution figure without blurring them.

    ``total_cost_usd`` is ``None`` only when NEITHER authority has anything —
    a run with model spend and no step meters still has a total. ``complete`` is
    the AND: a lower bound in either category is a lower bound overall.
    """
    step_total = step_rollup["total_cost_usd"]
    model_total = model_rollup["model_cost_usd"]
    metered = step_rollup["metered"] or model_rollup["model_invocation_count"] > 0
    total: float | None
    if step_total is None and model_total is None:
        total = None
    else:
        total = float(Decimal(str(step_total or 0)) + Decimal(str(model_total or 0)))
    return {
        "total_cost_usd": total,
        "step_cost_usd": step_total,
        "model_cost_usd": model_total,
        "metered": metered,
        "complete": step_rollup["complete"] and model_rollup["complete"],
        "model_invocation_count": model_rollup["model_invocation_count"],
        "model_unpriced_count": model_rollup["model_unpriced_count"],
    }


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_execution_cost_route(app: APIGatewayRestResolver) -> None:
    """Register the per-execution cost attribution route."""
    try:  # Lambda runtime — routes live at the code root next to auth.py
        from auth import check_permission
    except ImportError:  # pragma: no cover — package-context import for tests
        from pipelines.api.auth import check_permission

    @app.get("/pipelines/executions/<executionId>/cost")
    @check_permission("pipelines.costs:read")
    @tracer.capture_method
    def get_execution_cost(executionId: str):
        """Return the priced per-step breakdown for an execution."""
        ctx = get_current_context()
        execution = _get_exec_repository().get_execution(ctx.tenant_id, executionId)
        if execution is None:
            raise NotFoundError(f"Execution {executionId} not found")

        steps = _get_exec_repository().list_step_executions(ctx.tenant_id, executionId)
        step_costs = [build_step_cost(step) for step in steps]
        step_rollup = aggregate_costs(step_costs)
        unpriced = unpriced_services(step_costs)
        model_costs = _get_exec_repository().list_model_costs(ctx.tenant_id, executionId)
        rollup = combine_rollups(step_rollup, aggregate_model_costs(model_costs))

        logger.info(
            "Execution cost served",
            extra={
                "execution_id": executionId,
                "step_count": len(step_costs),
                "model_invocation_count": rollup["model_invocation_count"],
                "metered": rollup["metered"],
                "complete": rollup["complete"],
                "unpriced_count": len(unpriced),
            },
        )

        return json_response(
            data={
                "execution_id": executionId,
                # The basis for every number below. Never omit it.
                "price_book_version": PRICE_BOOK_VERSION,
                "price_book_region": PRICE_BOOK_REGION,
                "currency": "USD",
                # step + model. Each authority is also reported on its own.
                "total_cost_usd": rollup["total_cost_usd"],
                "step_cost_usd": rollup["step_cost_usd"],
                "model_cost_usd": rollup["model_cost_usd"],
                # False = nothing metered by either authority (not "it was free").
                "metered": rollup["metered"],
                # False = the total is a LOWER BOUND; see unpriced_services and
                # model_unpriced_count.
                "complete": rollup["complete"],
                "unpriced_services": unpriced,
                "model_invocation_count": rollup["model_invocation_count"],
                "model_unpriced_count": rollup["model_unpriced_count"],
                "model_invocations": [model_cost_line(record) for record in model_costs],
                "top_contributors": top_contributors(step_costs),
                "steps": step_costs,
            }
        )
