"""RunRepository.list_runs tests.

The run list is a Query — never a scan — on two overloaded partitions: per-actor
(GSI1 ``TENANT#{t}#ACTOR#{actorId}#RUNS``) and tenant-wide (GSI2
``TENANT#{t}#RUNS``), both keyed ``{startedAt}#{runId}`` and read newest first.
These cover ordering, the actor/agent/kind/status filters, the startedAt range,
cross-tenant isolation and opaque cursor paging.
"""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402


def _run(
    run_id, *, tenant_id="t-1", actor_id="u-1", started_at, agent_id=None, kind=None, status=None
):
    from domain.models import Run, RunKind, RunStatus

    base = {
        "run_id": run_id,
        "tenant_id": tenant_id,
        "kind": kind or RunKind.CHAT,
        "status": status or RunStatus.RUNNING,
        "actor": {"type": "user", "id": actor_id, "on_behalf_of": None},
        "root_run_id": run_id,
        "root_run_kind": RunKind.CHAT,
        "depth": 0,
        "remaining_delegation_depth": 3,
        "policy_snapshot_id": "ps-1",
        "cap": {"permissions": None, "source": "none"},
        "teams": {"team_ids": [], "source": "token-claim", "taken_at": "2026-10-25T00:00:00Z"},
        "memory_enabled": True,
        "agent_id": agent_id,
        "trace_id": "tr",
        "correlation_id": "c",
        "expires_at": "2026-10-25T09:00:00Z",
        "started_at": started_at,
    }
    return Run(**base)


def _seed(repo):
    # Three runs for actor u-1, one for u-2, across two agents / kinds / statuses.
    from domain.models import RunKind, RunStatus

    repo.put(_run("r1", started_at="2026-10-25T01:00:00Z", agent_id="a-1"))
    repo.put(_run("r2", started_at="2026-10-25T02:00:00Z", agent_id="a-2", kind=RunKind.TASK))
    repo.put(
        _run("r3", started_at="2026-10-25T03:00:00Z", agent_id="a-1", status=RunStatus.COMPLETED)
    )
    repo.put(_run("r4", actor_id="u-2", started_at="2026-10-25T04:00:00Z", agent_id="a-1"))


def test_tenant_wide_newest_first(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    _seed(repo)
    items, cursor = repo.list_runs("t-1", limit=50)
    # All four runs, newest startedAt first.
    assert [r.run_id for r in items] == ["r4", "r3", "r2", "r1"]
    assert cursor is None


def test_per_actor_list(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    _seed(repo)
    items, _ = repo.list_runs("t-1", actor_id="u-1", limit=50)
    assert [r.run_id for r in items] == ["r3", "r2", "r1"]
    # u-2's run is not in u-1's list.
    assert "r4" not in {r.run_id for r in items}


def test_filter_by_agent(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    _seed(repo)
    items, _ = repo.list_runs("t-1", agent_id="a-1", limit=50)
    assert {r.run_id for r in items} == {"r1", "r3", "r4"}


def test_filter_by_kind_and_status(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    _seed(repo)
    tasks, _ = repo.list_runs("t-1", kind="task", limit=50)
    assert {r.run_id for r in tasks} == {"r2"}
    completed, _ = repo.list_runs("t-1", status="completed", limit=50)
    assert {r.run_id for r in completed} == {"r3"}


def test_filter_by_started_range(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    _seed(repo)
    items, _ = repo.list_runs(
        "t-1",
        started_from="2026-10-25T02:00:00Z",
        started_to="2026-10-25T03:00:00Z",
        limit=50,
    )
    assert {r.run_id for r in items} == {"r2", "r3"}


def test_cursor_paging(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    _seed(repo)
    page1, cursor = repo.list_runs("t-1", limit=2)
    assert [r.run_id for r in page1] == ["r4", "r3"]
    assert cursor is not None
    page2, cursor2 = repo.list_runs("t-1", limit=2, cursor=cursor)
    assert [r.run_id for r in page2] == ["r2", "r1"]
    assert cursor2 is None


def test_tenant_isolation(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    _seed(repo)
    repo.put(_run("other", tenant_id="t-2", started_at="2026-10-25T05:00:00Z"))
    items, _ = repo.list_runs("t-1", limit=50)
    assert "other" not in {r.run_id for r in items}
    # And t-2 sees only its own.
    t2, _ = repo.list_runs("t-2", limit=50)
    assert {r.run_id for r in t2} == {"other"}
