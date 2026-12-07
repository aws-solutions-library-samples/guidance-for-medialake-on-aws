"""Gap 4: every agents log line carries runId, traceId and tenantId.

Set once per request with the Powertools logger's persistent keys. Where there
is no run (a registry route), runId is absent and the other two are present. A
key from the previous request in the same container never survives into the
next one. The interceptor also sets actorId, the bound run's actor.
"""

from __future__ import annotations

from test_routes_runs_list import _seed_run

TRACE = "Root=1-6727f0c1-3f1a2b3c4d5e6f7a8b9c0d1e;Parent=53995c3f42cd8ad8;Sampled=1"


def _keys(_handler_module):
    return _handler_module.logger.get_current_keys()


def test_a_run_route_carries_the_run_and_the_trace(invoke, agents_backend, claims, _handler_module):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    resp = invoke(
        "GET",
        "/agents/runs/run-1/events",
        claims=claims(tenant="t-1", user="u-1"),
        headers={"X-Amzn-Trace-Id": TRACE},
    )
    assert resp["statusCode"] == 200
    keys = _keys(_handler_module)
    assert keys["runId"] == "run-1"
    assert keys["traceId"] == "1-6727f0c1-3f1a2b3c4d5e6f7a8b9c0d1e"
    assert keys["tenantId"] == "t-1"


def test_a_registry_route_has_no_run_and_no_stale_run(
    invoke, agents_backend, claims, _handler_module
):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    who = claims(tenant="t-1", user="u-1")
    invoke("GET", "/agents/runs/run-1/events", claims=who, headers={"X-Amzn-Trace-Id": TRACE})
    invoke("GET", "/agents/skills", claims=who, headers={"X-Amzn-Trace-Id": "Root=1-a-b"})
    keys = _keys(_handler_module)
    assert "runId" not in keys
    assert (keys["traceId"], keys["tenantId"]) == ("1-a-b", "t-1")
