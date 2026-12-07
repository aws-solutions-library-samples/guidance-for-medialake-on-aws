"""Model spend attributed to a pipeline execution (news-persona decomposition, E-3).

WHY A SEPARATE LEDGER. Runtime compute and non-model external services are priced
from the units each step reports (``metered_units`` → ``price_book.py``). Model
spend is different: the Models Service already prices every invocation at the
moment it happens, against the rate that was in force, and announces it as a
``ModelInvoked`` event. Re-pricing tokens here from a second rate table would be
a second authority that can disagree with the first — so the Pipelines domain
keeps ONE ledger row per invocation, projected from that event, and treats it as
the only source of model cost. Step meters in a model-ledger service are shown
per step but never summed (``MODEL_LEDGER_SERVICES``).

WHAT IS AND IS NOT A NUMBER. The Models Service contract says ``cost.totalCost``
is ``null`` when an invocation could not be priced — never ``0``. A ledger row
keeps that distinction (``total_cost_usd`` is ``None`` and ``unpriced`` is True),
and the aggregate reports how many such rows there are instead of folding them
into a total that would then be a lower bound presented as the answer.

The event detail is camelCase (``tenantId``, ``callerContext.executionId``), unlike
most platform events — see the models domain (``backend/src/models/``), which publishes ``ModelInvoked``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel

#: Step-meter services whose spend the model ledger owns. A step meter in one of
#: these is a diagnostic (what a node saw), never a summand — summing it AND the
#: ledger row for the same call would count the call twice.
MODEL_LEDGER_SERVICES: frozenset[str] = frozenset({"bedrock"})


class ModelCostRecord(InternalModel):
    """One Models Service invocation attributed to one pipeline execution.

    ``invocation_id`` is the Models Service's id and the idempotency key: the same
    event delivered twice (EventBridge is at-least-once) writes one row.
    """

    invocation_id: str
    execution_id: str
    tenant_id: str
    pipeline_id: str | None = None
    node_id: str | None = None
    node_run_id: str | None = None
    logical_model_id: str
    provider: str | None = None
    provider_model_id: str | None = None
    invocation_type: str | None = None
    #: ``None`` = the Models Service could not price it (never 0).
    total_cost_usd: float | None = None
    currency: str = "USD"
    unpriced: bool = False
    #: Token / unit quantities as reported; absent keys were not measured.
    usage: dict[str, Any] = Field(default_factory=dict)
    executed_at: str | None = None
    source_service: str | None = None


def _string(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return None


def model_cost_from_event_detail(detail: dict[str, Any]) -> ModelCostRecord | None:
    """Build a ledger row from a ``ModelInvoked`` detail, or ``None`` when it cannot
    be attributed to an execution.

    Unattributed invocations (no ``callerContext.executionId``) are not an error —
    agents and console callers invoke models too — but they are not pipeline
    spend either, so they are counted by the worker and dropped here.
    """
    caller = detail.get("callerContext")
    caller = caller if isinstance(caller, dict) else {}
    execution_id = _string(caller.get("executionId"))
    invocation_id = _string(detail.get("invocationId"))
    tenant_id = _string(detail.get("tenantId"))
    model_id = _string(detail.get("logicalModelId"))
    if not (execution_id and invocation_id and tenant_id and model_id):
        return None

    cost = detail.get("cost")
    cost = cost if isinstance(cost, dict) else {}
    raw_total = cost.get("totalCost")
    total: float | None
    if isinstance(raw_total, int | float | Decimal) and not isinstance(raw_total, bool):
        total = float(raw_total)
    else:
        total = None

    usage = detail.get("usage")
    return ModelCostRecord(
        invocation_id=invocation_id,
        execution_id=execution_id,
        tenant_id=tenant_id,
        pipeline_id=_string(caller.get("pipelineId")),
        node_id=_string(caller.get("nodeId")),
        node_run_id=_string(caller.get("nodeRunId")),
        logical_model_id=model_id,
        provider=_string(detail.get("provider")),
        provider_model_id=_string(detail.get("providerModelId")),
        invocation_type=_string(detail.get("invocationType")),
        total_cost_usd=total,
        currency=_string(cost.get("currency")) or "USD",
        unpriced=total is None,
        usage=usage if isinstance(usage, dict) else {},
        executed_at=_string(detail.get("timestamp")),
        source_service=_string(detail.get("sourceService")),
    )


def aggregate_model_costs(records: list[ModelCostRecord]) -> dict[str, Any]:
    """Roll ledger rows up to one execution.

    ``model_cost_usd`` is ``None`` when there are no rows (nothing invoked — not
    "free"). ``complete`` is False when any row was unpriced, so the caller never
    presents a lower bound as the answer.
    """
    total = Decimal("0")
    unpriced = 0
    for record in records:
        if record.total_cost_usd is None:
            unpriced += 1
        else:
            total += Decimal(str(record.total_cost_usd))
    return {
        "model_cost_usd": float(total) if records else None,
        "model_invocation_count": len(records),
        "model_unpriced_count": unpriced,
        "complete": unpriced == 0,
    }


def model_cost_line(record: ModelCostRecord) -> dict[str, Any]:
    """Per-invocation line for the cost response — what a reader needs to see
    where model spend went, without the full event."""
    return {
        "invocation_id": record.invocation_id,
        "node_id": record.node_id,
        "node_run_id": record.node_run_id,
        "logical_model_id": record.logical_model_id,
        "provider": record.provider,
        "provider_model_id": record.provider_model_id,
        "invocation_type": record.invocation_type,
        "cost_usd": record.total_cost_usd,
        "unpriced": record.unpriced,
        "usage": record.usage,
        "executed_at": record.executed_at,
    }
