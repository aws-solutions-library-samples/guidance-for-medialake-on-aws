"""Agent cost reads: CostReport for one agent and for the tenant.

These routes keep their response shape in this change, so each answer holds
today's fields (total, currency, factCount, unpricedCount, dimensions, window,
from, to; and agents and agentCount for the tenant) beside the API's CostReport
fields (period, totals, byAgent, byModel). currencyConflicts means the same in
both. The Usage page reads the fields.

Facts are recorded where usage happens and priced by the Models domain's rates;
these routes only read them. An unpriced or price-unavailable fact is
counted, never summed as zero, and a fact in a second currency is named in
``currencyConflicts`` instead of being blended into the total.
Both routes read the hot window only.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

from domain.cost import summarize_cost_facts
from handler import app, tracer
from infra.cost_facts_repository import CostFactsRepository, summarize

from shared_utilities import get_current_context, json_response
from shared_utilities.cost import CostDimension, CostStatus

TABLE_NAME = os.environ.get("AGENTS_TABLE_NAME", "")


@app.get("/agents/<agent_id>/cost")
@tracer.capture_method
def get_agent_cost(agent_id: str):
    """CostReport for one agent over the hot window."""
    ctx = get_current_context()
    start, end = _range()
    facts = CostFactsRepository(TABLE_NAME).list_agent_facts(
        ctx.tenant_id, agent_id, start=start, end=end
    )
    body = {
        **_legacy_agent_cost(agent_id, facts, start, end),
        **cost_report(facts, start=start, end=end),
    }
    return json_response(body, convert_case=False)


@app.get("/agents/cost")
@tracer.capture_method
def get_domain_cost():
    """CostReport across every agent in the tenant.

    The same summary as the per-agent route, so totals, the unpriced counts and
    the refusal to blend currencies behave the same at both scopes.
    """
    ctx = get_current_context()
    start, end = _range()
    facts = CostFactsRepository(TABLE_NAME).list_tenant_facts(ctx.tenant_id, start=start, end=end)
    body = {**_legacy_domain_cost(facts, start, end), **cost_report(facts, start=start, end=end)}
    return json_response(body, convert_case=False)


def _range() -> tuple[str, str]:
    params = app.current_event.query_string_parameters or {}
    return str(params.get("from") or ""), str(params.get("to") or "")


def _domain_fact(item: dict[str, Any]) -> dict[str, Any]:
    """A stored shared CostFact as the flat fact ``summarize_cost_facts`` reads."""
    cost = item.get("cost") or {}
    caller = item.get("caller_context") or {}
    price_status = item.get("price_status") or (
        "priced" if str(cost.get("status", "")) == str(CostStatus.PRICED) else "unpriced"
    )
    return {
        "agent_id": str(item.get("agent_id") or caller.get("agent_id") or "unknown"),
        "model_profile_id": str(
            caller.get("model_profile_id") or item.get("resource_id") or "unknown"
        ),
        "cost": cost.get("amount"),
        "currency": cost.get("currency"),
        "price_status": price_status,
    }


def _tokens(item: dict[str, Any]) -> tuple[int, int]:
    if str(item.get("dimension", "")) != str(CostDimension.MODEL_TOKENS):
        return 0, 0
    quantity = item.get("quantity") or {}
    return int(quantity.get("input_tokens") or 0), int(quantity.get("output_tokens") or 0)


def cost_report(items: list[dict[str, Any]], *, start: str = "", end: str = "") -> dict[str, Any]:
    """CostReport from stored cost facts.

    Costs come from ``summarize_cost_facts``: a fact in a second currency is
    named in ``currencyConflicts`` and never summed. Token counts are
    summed over every model-token fact, priced or not, because usage happened
    whether or not it has a price yet. Money crosses as a number here because
    the contract types it so; it is built from Decimal, never accumulated as a float.
    """
    # Oldest first: the report's currency is that of the earliest priced fact.
    items = sorted(
        items, key=lambda item: (str(item.get("occurred_at", "")), str(item.get("fact_id", "")))
    )
    facts = [_domain_fact(item) for item in items]
    report = summarize_cost_facts(facts)

    tokens_by_agent: dict[str, list[int]] = {}
    tokens_by_model: dict[str, list[int]] = {}
    total_in = total_out = 0
    for item, fact in zip(items, facts, strict=True):
        tin, tout = _tokens(item)
        total_in += tin
        total_out += tout
        for bucket, key in (
            (tokens_by_agent, fact["agent_id"]),
            (tokens_by_model, fact["model_profile_id"]),
        ):
            pair = bucket.setdefault(key, [0, 0])
            pair[0] += tin
            pair[1] += tout

    def _rows(costs: dict[str, Decimal], tokens: dict[str, list[int]], key: str) -> list[dict]:
        ids = sorted(set(costs) | set(tokens), key=lambda i: (-costs.get(i, Decimal(0)), i))
        return [
            {
                key: i,
                "cost": float(costs.get(i, Decimal(0))),
                "inputTokens": tokens.get(i, [0, 0])[0],
                "outputTokens": tokens.get(i, [0, 0])[1],
            }
            for i in ids
        ]

    period: dict[str, str] = {}
    if start:
        period["from"] = start[:10]
    if end:
        period["to"] = end[:10]
    return {
        "period": period,
        "totals": {
            "inputTokens": total_in,
            "outputTokens": total_out,
            "cost": float(report.total),
            "currency": report.currency,
            "unpricedFacts": report.unpriced_facts,
            "priceUnavailableFacts": report.price_unavailable_facts,
        },
        "byAgent": _rows(report.by_agent, tokens_by_agent, "agentId"),
        "byModel": _rows(report.by_model, tokens_by_model, "modelProfileId"),
        "currencyConflicts": report.currency_conflicts,
    }


def _decimal_str(value: Decimal) -> str:
    """Today's cost amounts cross as strings, never floats."""
    return format(value, "f")


def _dimension_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "dimension": dimension,
            "count": bucket["count"],
            "amount": _decimal_str(bucket["amount"]),
            "unpriced": bucket["unpriced"],
        }
        for dimension, bucket in sorted(summary["byDimension"].items())
    ]


def _legacy_agent_cost(
    agent_id: str, facts: list[dict[str, Any]], start: str, end: str
) -> dict[str, Any]:
    summary = summarize(facts)
    return {
        "agentId": agent_id,
        "total": _decimal_str(summary["total"]),
        "currency": summary["currency"],
        "factCount": summary["factCount"],
        "unpricedCount": summary["unpricedCount"],
        "dimensions": _dimension_rows(summary),
        "window": "hot",
        "from": start,
        "to": end,
        "currencyConflicts": summary["currencyConflicts"],
    }


def _legacy_domain_cost(facts: list[dict[str, Any]], start: str, end: str) -> dict[str, Any]:
    summary = summarize(facts)
    by_agent: dict[str, dict[str, Any]] = {}
    for fact in facts:
        agent_id = str(fact.get("agent_id") or "")
        cost = fact.get("cost") or {}
        bucket = by_agent.setdefault(agent_id, {"count": 0, "amount": Decimal(0), "unpriced": 0})
        bucket["count"] += 1
        if str(cost.get("status", "")) != str(CostStatus.PRICED) or cost.get("amount") is None:
            bucket["unpriced"] += 1
            continue
        amount = cost["amount"]
        bucket["amount"] += amount if isinstance(amount, Decimal) else Decimal(str(amount))
    return {
        "total": _decimal_str(summary["total"]),
        "currency": summary["currency"],
        "factCount": summary["factCount"],
        "unpricedCount": summary["unpricedCount"],
        "agentCount": len(by_agent),
        "agents": [
            {
                "agentId": agent_id,
                "count": bucket["count"],
                "amount": _decimal_str(bucket["amount"]),
                "unpriced": bucket["unpriced"],
            }
            for agent_id, bucket in sorted(
                by_agent.items(), key=lambda kv: (-kv[1]["amount"], -kv[1]["count"], kv[0])
            )
        ],
        "dimensions": _dimension_rows(summary),
        "window": "hot",
        "from": start,
        "to": end,
        "currencyConflicts": summary["currencyConflicts"],
    }
