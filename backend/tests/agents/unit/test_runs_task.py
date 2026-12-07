"""RunService task-run rules (tests first).

Plan group: 'task runs: trust rule, actor, tools and cap, team snapshot,
72-hour timeout, one callback, and the context they get'.
Detail doc: ``test_task_trust_actor_tools_cap``,
``test_task_team_snapshot_72h_one_callback_context_BR14``.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))
_UNIT = Path(__file__).resolve().parent
if str(_UNIT) not in sys.path:
    sys.path.insert(0, str(_UNIT))

from domain import models as m  # noqa: E402
from domain.errors import FabricError, FabricErrorCode  # noqa: E402
from runs_fakes import build_service, ingest_batch, task_start_request  # noqa: E402

AGENT_TASK_SET = ["agents:invoke"]


def test_task_trust_actor_tools_cap():
    """trust rule (only the agent-task-node principal, same tenant,
    valid executionArn); actor (the triggering user, else the pipeline);
    tools (toolsAllowed ∩ effective tools, agent-task cap, 300 s default
    budget)."""
    svc, deps = build_service()

    # A caller that is not the node principal is refused ACTOR_MISMATCH.
    with pytest.raises(FabricError) as ei:
        svc.start_task_run(task_start_request(principal="someone-else"))
    assert ei.value.code == FabricErrorCode.ACTOR_MISMATCH
    assert deps.runs.all() == []

    # Tenant tag mismatch is refused.
    with pytest.raises(FabricError):
        svc.start_task_run(task_start_request(role_tenant="t-other"))

    # With triggeredBy the actor is that user.
    run = deps.runs.get(svc.start_task_run(task_start_request(triggered_by="u-7")).run_id)
    assert run.actor == {"type": "user", "id": "u-7", "on_behalf_of": None}

    # Without triggeredBy the actor is the pipeline.
    run2 = deps.runs.get(svc.start_task_run(task_start_request(triggered_by=None)).run_id)
    assert run2.actor["type"] == "pipeline"
    assert run2.actor["id"] == "pipeline-1"

    # Grant = toolsAllowed ∩ effective tools; cap = agent-task set.
    run3 = deps.runs.get(
        svc.start_task_run(task_start_request(tools_allowed=["s-tool", "x-tool"])).run_id
    )
    assert run3.cap == {"permissions": AGENT_TASK_SET, "source": "agent-task"}
    assert run3.task["toolsAllowed"] == ["s-tool"]  # x-tool not in effective tools
    assert run3.active_time_budget_seconds == 300  # default timeoutSeconds


def test_task_team_snapshot_72h_one_callback_context_BR14():
    """team snapshot from the triggering user's groups (empty without
    triggeredBy); the step waits timeoutSeconds + 72h, callbackDeadline
    = createdAt + that; one callback per token; the node invokes
    the runtime with the run id only."""
    svc, deps = build_service(
        now="2026-10-25T00:00:00Z",
        user_groups=["team-a", "team-z"],
        tenant_teams=["team-a"],
    )

    # With triggeredBy, the snapshot is the user's groups kept to tenant.
    run = deps.runs.get(
        svc.start_task_run(task_start_request(triggered_by="u-7", timeout_seconds=300)).run_id
    )
    assert run.teams["team_ids"] == ["team-a"]
    assert run.teams["source"] == "cognito-groups"

    # callbackDeadline = createdAt + timeoutSeconds + 72h.
    # 2026-10-25T00:00:00Z + 300s + 72h = 2026-10-28T00:05:00Z
    assert run.task["callbackDeadline"] == "2026-10-28T00:05:00Z"

    # Without triggeredBy the snapshot is empty.
    run2 = deps.runs.get(svc.start_task_run(task_start_request(triggered_by=None)).run_id)
    assert run2.teams["team_ids"] == []

    # A finished task run answers its token exactly once; a repeat is
    # ignored.
    svc.ingest(run.run_id, ingest_batch(batch_sequence=0, first_type="RunStarted"))
    svc.end_run(run.run_id, status=m.TerminalStatus.COMPLETED, reason=None)
    first = svc.answer_task_callback(run.run_id)
    assert first is not None and first.answered is True
    second = svc.answer_task_callback(run.run_id)
    assert second.answered is False  # already answered; ignored

    # The node invokes the runtime with the run id only — no task text,
    # grant, tenant, actor or token in the payload.
    payload = svc.runtime_invoke_payload(run.run_id)
    assert payload == {"runId": run.run_id}


def test_task_run_refuses_unavailable_agent_BR14_1():
    """A task run for an agent not available to the tenant is refused
    (422), and no run is created."""
    svc, deps = build_service(agent_available=False)
    with pytest.raises(FabricError):
        svc.start_task_run(task_start_request())
    assert deps.runs.all() == []
