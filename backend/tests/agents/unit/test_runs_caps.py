"""RunService caps per run kind and team snapshots (tests first).

Covers (caps per run kind — RunCap) and (every run kind pins a
defined permission cap) and (the team snapshot kept to the tenant's
teams). The plan groups these as 'caps per run kind (RunCap) and team
snapshots (CON TeamSnapshot)'.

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

from domain import runs as r  # noqa: E402
from domain.errors import FabricError, FabricErrorCode  # noqa: E402
from runs_fakes import (  # noqa: E402
    build_service,
    chat_start_request,
)

AGENT_TASK_SET = ["agents:invoke"]


def test_caps_per_run_kind_BR7_4():
    """chat -> null (no narrowing); child -> a copy of the parent's cap; task ->
    the agent-task set; external -> externalClients.permissionCap or the
    agent-task set when null (RunCap)."""
    svc, deps = build_service()

    # chat: cap permissions is None, source 'none'.
    chat = deps.runs.get(svc.start_run(chat_start_request()).run_id)
    assert chat.cap == {"permissions": None, "source": "none"}

    # child: copies the parent's cap verbatim.
    parent_cap = {"permissions": ["agents:invoke"], "source": "agent-task"}
    child_cap = svc.resolve_cap(kind=r.RunKind.CHILD, parent_cap=parent_cap)
    assert child_cap == {"permissions": ["agents:invoke"], "source": "parent"}

    # task: the fixed agent-task set.
    task_cap = svc.resolve_cap(kind=r.RunKind.TASK)
    assert task_cap == {"permissions": AGENT_TASK_SET, "source": "agent-task"}

    # external with a configured cap: that cap.
    ext_cap = svc.resolve_cap(kind=r.RunKind.EXTERNAL, external_permission_cap=["agents:read"])
    assert ext_cap == {"permissions": ["agents:read"], "source": "external-cap"}

    # external with no configured cap: the agent-task set.
    ext_default = svc.resolve_cap(kind=r.RunKind.EXTERNAL, external_permission_cap=None)
    assert ext_default == {"permissions": AGENT_TASK_SET, "source": "agent-task"}


def test_team_snapshot_BR7_5():
    """A chat run's team snapshot is the verified token's custom:teams claim,
    kept to the tenant's teams; a failed teams lookup fails the start retryably
    and stores no partial snapshot (TeamSnapshot)."""
    svc, deps = build_service(token_teams=["team-a", "team-x"], tenant_teams=["team-a"])

    run = deps.runs.get(svc.start_run(chat_start_request()).run_id)
    # kept to the tenant's teams: team-x is dropped.
    assert run.teams["team_ids"] == ["team-a"]
    assert run.teams["source"] == "token-claim"
    assert "taken_at" in run.teams

    # A failed teams lookup -> retryable failure, no run, no partial snapshot.
    svc2, deps2 = build_service(teams_lookup_fails=True)
    with pytest.raises(FabricError) as ei:
        svc2.start_run(chat_start_request())
    assert ei.value.code == FabricErrorCode.POLICY_CONFLICT or ei.value.retryable
    assert deps2.runs.all() == []
