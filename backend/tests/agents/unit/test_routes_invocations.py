"""Invocation reads, served from Fabric runs.

``GET /agents/{agentId}/invocations``, ``GET /agents/invocations/recent`` and
``GET /agents/invocations/{id}`` keep the invocations contract: one row shape on every
tier, the tier that answered in ``meta``. The hot tier is the Fabric run list;
one run is one invocation, keyed by the run id.
"""

from __future__ import annotations

import pytest

from .test_routes_runs_list import _seed_run

READER = "agents:read"


def _items(resp):
    body = resp["body"]
    data = body["data"]
    return data["items"] if isinstance(data, dict) else data


def test_recent_lists_the_tenants_agent_runs_as_invocations(invoke, agents_backend, claims):
    from domain.models import RunStatus

    _seed_run(
        agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1", status=RunStatus.COMPLETED
    )
    _seed_run(agents_backend, run_id="run-2", tenant_id="t-1", actor_id="u-2")
    _seed_run(agents_backend, run_id="run-x", tenant_id="t-2", actor_id="u-9")
    resp = invoke(
        "GET", "/agents/invocations/recent", claims=claims(tenant="t-1", permissions=READER)
    )
    assert resp["statusCode"] == 200, resp["body"]
    rows = {r["invocationId"]: r for r in _items(resp)}
    assert set(rows) == {"run-1", "run-2"}
    assert rows["run-1"]["status"] == "SUCCEEDED"
    assert rows["run-2"]["status"] == "IN_PROGRESS"
    assert rows["run-1"]["agentId"] == "agent-1"
    assert resp["body"]["meta"]["searchedTier"] == "hot"


def test_the_agents_list_is_scoped_to_one_agent(invoke, agents_backend, claims):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1", agent_id="agent-1")
    _seed_run(agents_backend, run_id="run-2", tenant_id="t-1", actor_id="u-1", agent_id="agent-2")
    resp = invoke(
        "GET", "/agents/agent-2/invocations", claims=claims(tenant="t-1", permissions=READER)
    )
    assert resp["statusCode"] == 200, resp["body"]
    assert [r["invocationId"] for r in _items(resp)] == ["run-2"]


def test_one_invocation_is_one_run(invoke, agents_backend, claims):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    resp = invoke(
        "GET", "/agents/invocations/run-1", claims=claims(tenant="t-1", permissions=READER)
    )
    assert resp["statusCode"] == 200, resp["body"]
    assert resp["body"]["data"]["invocationId"] == "run-1"
    other = invoke(
        "GET", "/agents/invocations/run-1", claims=claims(tenant="t-2", permissions=READER)
    )
    assert other["statusCode"] == 404


@pytest.mark.parametrize("limit", ["0", "201", "x"])
def test_a_bad_limit_is_refused(invoke, agents_backend, claims, limit):
    resp = invoke(
        "GET",
        "/agents/invocations/recent",
        claims=claims(tenant="t-1", permissions=READER),
        query={"limit": limit},
    )
    assert resp["statusCode"] == 400


def test_an_unconfigured_deeper_tier_is_refused(invoke, agents_backend, claims, monkeypatch):
    monkeypatch.delenv("INVOCATIONS_ARCHIVE_READER_FUNCTION", raising=False)
    resp = invoke(
        "GET",
        "/agents/invocations/recent",
        claims=claims(tenant="t-1", permissions=READER),
        query={"tier": "archive"},
    )
    assert resp["statusCode"] == 400
