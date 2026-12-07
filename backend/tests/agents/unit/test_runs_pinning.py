"""RunService pinning and the registry snapshot (tests first).

Covers pinning (a run resolves and pins everything before anything streams),
and the registry snapshot (the immutable audit record of what the run used).

RunService is pure domain logic: repositories, clock, id factory and the rates
port are injected as protocols/callables. No AWS imports here, no boto3 in
``domain/runs.py``.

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
from runs_fakes import build_service, chat_start_request  # noqa: E402


def test_pins_registry_snapshot_BR7_1():
    """A chat run resolves the version, model, policy snapshot, cap, teams and a
    healthy deployment, writes them into the run and its registry snapshot, and
    only then returns — no run is created when any step fails."""
    svc, deps = build_service()
    req = chat_start_request()

    result = svc.start_run(req)

    # The run row carries the pinned references.
    run = deps.runs.get(result.run_id)
    assert run is not None
    assert run.status == m.RunStatus.STARTING
    assert run.agent_id == req.agent_id
    assert run.agent_version == "1.0.0"
    assert run.model_profile_id == "mp-1"
    assert run.policy_snapshot_id == "ps-1"
    assert run.deployment_id == "d-1"
    assert run.registry_snapshot_id is not None
    assert run.cap["source"] == "none"  # chat cap is null narrowing
    assert run.memory_enabled is True

    # The registry snapshot is the audit record of every version pinned.
    snap = deps.snapshots.get(run.registry_snapshot_id)
    assert snap is not None
    assert snap.run_id == result.run_id
    assert snap.agent_version_ref["version"] == "1.0.0"
    assert snap.model_profile_ref == "mp-1"
    assert snap.provider_model_id == "anthropic.claude-sonnet"
    assert snap.deployment_id == "d-1"


def test_pins_registry_snapshot_no_run_on_failure_BR7_1():
    """IF any resolution step fails THEN no run and no snapshot is written
    (the pinning rule's violation clause: 'No run is created when any step fails')."""
    svc, deps = build_service(healthy_deployment=False)
    req = chat_start_request()

    with pytest.raises(FabricError) as ei:
        svc.start_run(req)
    assert ei.value.code == FabricErrorCode.NO_HEALTHY_DEPLOYMENT

    assert deps.runs.all() == []
    assert deps.snapshots.all() == []


def test_snapshot_immutable_FR4_3_FR3_6():
    """The registry snapshot is immutable once written: a second write to the
    same snapshot id is refused."""
    svc, deps = build_service()
    result = svc.start_run(chat_start_request())
    run = deps.runs.get(result.run_id)
    snap = deps.snapshots.get(run.registry_snapshot_id)

    with pytest.raises(Exception):  # noqa: B017 — the repo refuses a rewrite
        deps.snapshots.put(snap)  # already present -> conditional put fails
