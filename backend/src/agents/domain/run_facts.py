"""How a Fabric run row maps onto the conformed invocation contract.

One Fabric run is one invocation, keyed by the run id. The
mapping is pure (no AWS), and two Lambdas need it: the invocations projector, which
exports run rows to the lake, and the agents API's ``GET /agents/invocations/recent``,
which answers from hot run rows. It lived in the projector's handler, which the API
imported as ``workers.invocations_projector.handler``; the API Lambda is packaged from
``backend/src/agents/api`` and never ships ``workers/``, so that route failed with
``ModuleNotFoundError`` and API Gateway answered 502. The domain layer ships to both.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from shared_utilities.invocation import (
    InvocationDomain,
    InvocationFact,
    InvocationStatus,
    conformed_cost,
    normalise_timestamp,
    normalise_usage_keys,
)

#: The Fabric run row (base key ``SK = META``, ``record_type = fabric_run``).
RUN_SK = "META"
RUN_RECORD_TYPE = "fabric_run"

#: Fabric run status -> the conformed status. ``partial`` and ``outcome-unknown``
#: did not do what was asked, so they read as FAILED; the run's own status is kept
#: in ``attributes.run_status``.
_RUN_STATUS = {
    "starting": InvocationStatus.IN_PROGRESS,
    "running": InvocationStatus.IN_PROGRESS,
    "awaiting-input": InvocationStatus.IN_PROGRESS,
    "awaiting-approval": InvocationStatus.IN_PROGRESS,
    "awaiting-authorization": InvocationStatus.IN_PROGRESS,
    "completed": InvocationStatus.SUCCEEDED,
    "failed": InvocationStatus.FAILED,
    "partial": InvocationStatus.FAILED,
    "outcome-unknown": InvocationStatus.FAILED,
    "cancelled": InvocationStatus.CANCELLED,
}

#: Run fields worth keeping that no cross-domain reader needs.
_RUN_ATTRIBUTE_FIELDS = (
    "kind",
    "agent_version",
    "model_profile_id",
    "deployment_id",
    "parent_run_id",
    "root_run_id",
    "delegation_id",
    "terminal_reason",
)


def jsonable(value: Any) -> Any:
    """Coerce deserialised DynamoDB values into ones JSON keeps as-is.

    ``TypeDeserializer`` turns every ``N`` into a ``Decimal``, which ``json.dumps``
    with ``default=str`` would render as a STRING. A token count arriving in the lake
    as ``"100"`` cannot be summed by Athena without a cast at every read, and silently
    breaks any aggregation that forgets one.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    return value


def is_run_row(item: dict[str, Any]) -> bool:
    """A Fabric run row that names its agent: the only rows projected."""
    return (
        item.get("record_type") == RUN_RECORD_TYPE
        and item.get("SK", RUN_SK) == RUN_SK
        and bool(item.get("agent_id"))
    )


def run_to_fact(item: dict[str, Any]) -> InvocationFact:
    """Map one Fabric run row onto the conformed contract (one run, one invocation)."""
    run_status = str(item.get("status") or "")
    status = _RUN_STATUS.get(run_status, InvocationStatus.IN_PROGRESS)
    summary = jsonable(item.get("usage_summary") or {})
    usage = normalise_usage_keys(
        {
            name: summary[name]
            for name in ("input_tokens", "output_tokens")
            if summary.get(name) is not None
        }
    )
    cost = conformed_cost(
        summary.get("cost"),
        summary.get("currency"),
        unpriced_reason="PARTIALLY_PRICED" if summary.get("price_pending") else "",
    )
    actor = item.get("actor") or {}
    caller_context = {"agent_id": str(item["agent_id"])}
    if item.get("session_id"):
        caller_context["session_id"] = str(item["session_id"])
    attributes = {
        key: jsonable(item[key]) for key in _RUN_ATTRIBUTE_FIELDS if item.get(key) not in (None, "")
    }
    attributes["run_status"] = run_status
    if actor.get("type"):
        attributes["actor_type"] = str(actor["type"])
    fact = InvocationFact.started(
        tenant_id=str(item["tenant_id"]),
        domain=InvocationDomain.AGENTS,
        scope_id=str(item["agent_id"]),
        source_service="agents",
        invocation_id=str(item["run_id"]),
        started_at=normalise_timestamp(str(item["started_at"])),
        correlation_id=str(item.get("correlation_id") or ""),
        caller_context=caller_context,
        usage=usage,
        attributes=attributes,
        cost=cost,
    )
    if not status.is_terminal:
        return fact
    ended_at = item.get("ended_at")
    return fact.completed(
        status=status,
        completed_at=normalise_timestamp(str(ended_at)) if ended_at else fact.started_at,
        error_code=(
            str(item.get("terminal_reason") or run_status or "ERROR").upper()
            if status is InvocationStatus.FAILED
            else ""
        ),
        error_message="",
    )
