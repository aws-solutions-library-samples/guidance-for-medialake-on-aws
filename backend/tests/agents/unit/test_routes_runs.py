"""The run routes (run core).

Driven through the real handler against the moto agents table. The focus is the
route-boundary authorization these routes own: a run id from another tenant is
answered 404, the caller's own run reads back, and client-timings is the
caller's own runs only.

The start and resume routes need the start-time run catalog (registry/policy/
router) that Steps 16-18 assemble; they are exercised by those steps' suites.
"""

from __future__ import annotations

from domain.models import Run, RunKind, RunStatus


def _seed_run(table, *, run_id, tenant_id, actor_id):
    from infra.fabric_repositories import RunRepository

    run = Run(
        run_id=run_id,
        tenant_id=tenant_id,
        kind=RunKind.CHAT,
        status=RunStatus.RUNNING,
        actor={"type": "user", "id": actor_id, "on_behalf_of": None},
        session_id="s-1",
        root_run_id=run_id,
        root_run_kind=RunKind.CHAT,
        remaining_delegation_depth=3,
        policy_snapshot_id="ps-1",
        cap={},
        teams={},
        memory_enabled=False,
        trace_id="trace-1",
        correlation_id="corr-1",
        expires_at="2099-01-01T00:00:00Z",
        started_at="2026-01-01T00:00:00Z",
    )
    RunRepository(table.name).put(run)
    return run


def test_cross_tenant_runid_404_BR1_3(invoke, agents_backend, claims):
    """A run that belongs to another tenant answers 404 — it behaves as if it
    does not exist, never revealing that the id exists elsewhere."""
    _seed_run(agents_backend, run_id="run-other", tenant_id="t-2", actor_id="u-9")

    resp = invoke("GET", "/agents/runs/run-other", claims=claims(tenant="t-1", user="u-1"))
    assert resp["statusCode"] == 404


def test_start_get_list(invoke, agents_backend, claims):
    """The caller reads back their own run; an empty run list is a valid agents API
    ``RunList`` envelope (the timeline query is wired with the run index)."""
    _seed_run(agents_backend, run_id="run-mine", tenant_id="t-1", actor_id="u-1")

    got = invoke("GET", "/agents/runs/run-mine", claims=claims(tenant="t-1", user="u-1"))
    assert got["statusCode"] == 200
    assert got["body"]["data"]["id"] == "run-mine"
    assert got["body"]["data"]["kind"] == "chat"

    listed = invoke("GET", "/agents/runs", claims=claims(tenant="t-1", user="u-1"))
    assert listed["statusCode"] == 200
    assert "items" in listed["body"]["data"]
    assert "pagination" in listed["body"]["data"]


def test_input_and_cancel(invoke, agents_backend, claims):
    """Cancel runs the tenant boundary check first: another tenant's run is 404."""
    _seed_run(agents_backend, run_id="run-mine", tenant_id="t-1", actor_id="u-1")
    _seed_run(agents_backend, run_id="run-other", tenant_id="t-2", actor_id="u-9")

    other = invoke("POST", "/agents/runs/run-other/cancel", claims=claims(tenant="t-1", user="u-1"))
    assert other["statusCode"] == 404


def test_client_timings_other_run_is_404(invoke, agents_backend, claims):
    """Q10 A: client-timings is the caller's own runs only; another user's run in
    the same tenant is a 404."""
    _seed_run(agents_backend, run_id="run-someone", tenant_id="t-1", actor_id="u-9")

    resp = invoke(
        "POST",
        "/agents/runs/run-someone/client-timings",
        claims=claims(tenant="t-1", user="u-1"),
        body={"firstTokenMs": 120, "stallCount": 0},
    )
    assert resp["statusCode"] == 404


def test_client_timings_own_run_204(invoke, agents_backend, claims):
    _seed_run(agents_backend, run_id="run-mine", tenant_id="t-1", actor_id="u-1")

    resp = invoke(
        "POST",
        "/agents/runs/run-mine/client-timings",
        claims=claims(tenant="t-1", user="u-1"),
        body={"firstTokenMs": 120, "stallCount": 2},
    )
    assert resp["statusCode"] == 204
