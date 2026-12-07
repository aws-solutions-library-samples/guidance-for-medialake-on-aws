"""GET /agents/cost and GET /agents/{agentId}/cost answer the agents API's CostReport."""

from __future__ import annotations

import dataclasses
from decimal import Decimal

from c1_schemas import validate


def _fact(
    table,
    *,
    turn,
    agent_id,
    amount=None,
    currency="USD",
    model="anthropic.claude",
    tokens=(100, 50),
    tenant="t-1",
    at="2026-10-20T10:00:00Z",
):
    from infra.cost_facts_repository import CostFactsRepository

    from shared_utilities.cost import CostDimension, CostFact, CostStatus

    common = {
        "tenant_id": tenant,
        "dimension": CostDimension.MODEL_TOKENS,
        "source_service": "agents",
        "provider": "bedrock",
        "resource_id": model,
        "region": "us-east-1",
        "quantity": {"input_tokens": tokens[0], "output_tokens": tokens[1]},
        "caller_context": {"agent_id": agent_id, "turn_id": turn},
        "work_id": turn,
        "occurred_at": at,
    }
    fact = CostFact.unpriced(**common)
    if amount is not None:
        fact = dataclasses.replace(
            fact,
            status=CostStatus.PRICED,
            amount=Decimal(amount),
            currency=currency,
            rate_ref={"rate_id": "r1", "rate_version": "v1"},
        )
    CostFactsRepository(table.name).put_fact(fact)
    return fact


def test_domain_cost_is_a_c1_cost_report(invoke, agents_backend, claims):
    _fact(agents_backend, turn="t1", agent_id="agent-a", amount="0.30")
    _fact(agents_backend, turn="t2", agent_id="agent-b", amount="0.10")
    _fact(agents_backend, turn="t3", agent_id="agent-a")  # unpriced

    resp = invoke("GET", "/agents/cost", claims=claims(tenant="t-1"))
    assert resp["statusCode"] == 200
    report = resp["body"]["data"]
    validate("CostReport", report)
    assert report["totals"]["cost"] == 0.4
    assert report["totals"]["currency"] == "USD"
    assert report["totals"]["unpricedFacts"] == 1
    # Tokens count usage whether or not it has a price yet.
    assert report["totals"]["inputTokens"] == 300
    assert report["totals"]["outputTokens"] == 150
    # Biggest spender first.
    assert [row["agentId"] for row in report["byAgent"]] == ["agent-a", "agent-b"]
    assert report["byAgent"][0]["inputTokens"] == 200
    assert report["currencyConflicts"] == []
    # Today's fields stay beside the agents API's (ISPEC: the shape is kept in the change).
    assert report["total"] == "0.40"
    assert report["unpricedCount"] == 1
    assert [a["agentId"] for a in report["agents"]] == ["agent-a", "agent-b"]
    assert report["window"] == "hot"


def test_a_second_currency_is_named_and_never_summed_A8(invoke, agents_backend, claims):
    _fact(
        agents_backend,
        turn="t1",
        agent_id="agent-a",
        amount="1.00",
        currency="USD",
        at="2026-10-20T09:00:00Z",
    )
    _fact(
        agents_backend,
        turn="t2",
        agent_id="agent-a",
        amount="5.00",
        currency="EUR",
        at="2026-10-20T10:00:00Z",
    )

    report = invoke("GET", "/agents/cost", claims=claims(tenant="t-1"))["body"]["data"]
    validate("CostReport", report)
    assert report["totals"]["cost"] == 1.0
    assert report["currencyConflicts"] == ["EUR"]
    assert report["totals"]["unpricedFacts"] == 1


def test_agent_cost_is_scoped_to_the_agent(invoke, agents_backend, claims):
    _fact(agents_backend, turn="t1", agent_id="agent-a", amount="0.30")
    _fact(agents_backend, turn="t2", agent_id="agent-b", amount="0.10")

    resp = invoke("GET", "/agents/agent-a/cost", claims=claims(tenant="t-1"))
    assert resp["statusCode"] == 200
    report = resp["body"]["data"]
    validate("CostReport", report)
    assert [row["agentId"] for row in report["byAgent"]] == ["agent-a"]
    assert report["totals"]["cost"] == 0.3
    assert report["agentId"] == "agent-a"
    assert report["total"] == "0.30"


def test_another_tenants_facts_are_not_counted(invoke, agents_backend, claims):
    _fact(agents_backend, turn="t1", agent_id="agent-a", amount="0.30", tenant="t-2")

    report = invoke("GET", "/agents/cost", claims=claims(tenant="t-1"))["body"]["data"]
    validate("CostReport", report)
    assert report["totals"]["cost"] == 0
    assert report["byAgent"] == []


def test_the_range_is_echoed_as_dates(invoke, agents_backend, claims):
    report = invoke(
        "GET",
        "/agents/cost",
        claims=claims(tenant="t-1"),
        query={"from": "2026-10-01T00:00:00Z", "to": "2026-10-31T23:59:59Z"},
    )["body"]["data"]
    validate("CostReport", report)
    assert report["period"] == {"from": "2026-10-01", "to": "2026-10-31"}
