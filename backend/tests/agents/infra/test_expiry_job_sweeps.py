"""The expiry job over real repositories.

Without a due pointer per put, every FABRIC#DUE# sweep partition except UNPRICED
stays empty and the job closes nothing. The repositories write them from each row's state; these drive the handler over a moto table
and check that each sweep acts, clears what it handled, and that reconciliation
closes what nothing else did and counts it for A18.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import infra.fabric_repositories as fr
import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "expiry_job"


@pytest.fixture
def job(aws, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "agents_expiry_job_handler_s68", _WORKER / "handler.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(_WORKER))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(_WORKER))
    clock = {"now": "2026-10-25T00:00:00Z"}
    monkeypatch.setattr(module, "utc_iso", lambda: clock["now"])
    counted: list[tuple[str, int, dict]] = []
    monkeypatch.setattr(
        module, "_count", lambda name, value, **dims: counted.append((name, value, dims))
    )
    table = aws["agents_table"]
    for name, cls in (
        ("_due_repo", fr.DueRepository),
        ("_run_repo", fr.RunRepository),
        ("_action_repo", fr.ActionRepository),
        ("_interrupt_repo", fr.InterruptRepository),
    ):
        monkeypatch.setattr(module, name, lambda cls=cls: cls(table=table))
    monkeypatch.setattr(module, "_relay", lambda: None)
    yield module, clock, table, counted
    sys.modules.pop(spec.name, None)


def _run(**kw):
    sys.path.insert(0, str(Path(__file__).parent))
    from test_run_repository import _run as make

    return make(**kw)


def _pointers(table, pk):
    return fr.DueRepository(table=table).due(pk, now="2099-01-01T00:00:00Z", limit=100)


def test_a_run_whose_runtime_never_started_fails_and_its_pointer_goes(job):
    module, clock, table, _ = job
    from domain.models import RunStatus

    fr.RunRepository(table=table).put(_run(runtime_expected_by="2026-10-25T00:02:00Z"))
    clock["now"] = "2026-10-25T00:03:00Z"
    module.sweep_all()
    run = fr.RunRepository(table=table).get("run-1", tenant_id="t-1")
    assert run.status is RunStatus.FAILED and run.terminal_reason == "runtime-not-started"
    assert _pointers(table, fr.DUE_RUNTIME_PK) == []


def test_an_expired_interrupt_cancels_its_run_BR10_5(job):
    module, clock, table, _ = job
    from domain.models import RunStatus
    from test_due_pointers import _interrupt

    fr.RunRepository(table=table).put(
        _run(status=RunStatus.AWAITING_APPROVAL, open_interrupt_id="int-1")
    )
    fr.InterruptRepository(table=table).put(_interrupt(kind="approval"))
    clock["now"] = "2026-10-25T01:00:01Z"
    module.sweep_all()
    run = fr.RunRepository(table=table).get("run-1", tenant_id="t-1")
    assert run.status is RunStatus.CANCELLED and run.terminal_reason == "approval-expired"
    assert _pointers(table, fr.DUE_OPEN_INTERRUPT_PK) == []


def test_an_executing_action_waits_while_its_run_is_open_then_ends_outcome_unknown_BR9_9(job):
    module, clock, table, _ = job
    from domain.models import ActionStatus, RunStatus
    from test_due_pointers import _action

    runs = fr.RunRepository(table=table)
    runs.put(_run(status=RunStatus.RUNNING))
    fr.ActionRepository(table=table).put_action(_action())
    clock["now"] = "2026-10-25T00:10:00Z"
    module.sweep_all()
    assert (
        fr.ActionRepository(table=table).get_by_id("t-1", "act-1").status is ActionStatus.EXECUTING
    )
    (later,) = _pointers(table, fr.DUE_EXECUTING_ACTION_PK)
    assert later["due_at"] > "2026-10-25T00:10:00Z"  # re-pointed, not dropped

    runs.put(_run(status=RunStatus.COMPLETED, ended_at="2026-10-25T00:20:00Z"))
    clock["now"] = "2026-10-25T00:40:00Z"
    module.sweep_all()
    action = fr.ActionRepository(table=table).get_by_id("t-1", "act-1")
    assert action.status is ActionStatus.OUTCOME_UNKNOWN
    assert action.outcome_detail == "no-outcome-after-run-end"
    assert _pointers(table, fr.DUE_EXECUTING_ACTION_PK) == []


def test_reconciliation_closes_a_run_left_open_and_counts_it_A18(job):
    module, clock, table, counted = job
    from domain.models import RunStatus

    fr.RunRepository(table=table).put(_run(status=RunStatus.RUNNING))
    clock["now"] = "2026-10-26T01:00:01Z"  # expiresAt 01:00 + 24 h
    module.sweep_all()
    run = fr.RunRepository(table=table).get("run-1", tenant_id="t-1")
    assert run.status is RunStatus.OUTCOME_UNKNOWN and run.terminal_reason == "no-terminal-record"
    assert ("MissingTerminalRecords", 1, {"Target": "run"}) in counted
    assert _pointers(table, fr.DUE_RECONCILE_PK) == []


def test_reconciliation_drops_the_pointer_of_a_finished_run_without_counting(job):
    module, clock, table, counted = job
    from domain.models import RunStatus

    runs = fr.RunRepository(table=table)
    runs.put(_run(status=RunStatus.RUNNING))
    runs.put(_run(status=RunStatus.COMPLETED, ended_at="2026-10-25T00:05:00Z"))
    clock["now"] = "2026-10-26T02:00:00Z"
    module.sweep_all()
    assert not [c for c in counted if c[0] == "MissingTerminalRecords" and c[1]]
    assert _pointers(table, fr.DUE_RECONCILE_PK) == []


def test_reconciliation_re_points_a_run_whose_expiry_moved_on(job):
    module, clock, table, _ = job
    from domain.models import RunStatus

    runs = fr.RunRepository(table=table)
    runs.put(_run(status=RunStatus.RUNNING))
    runs.put(_run(status=RunStatus.AWAITING_INPUT, expires_at="2026-10-28T00:00:00Z"))
    clock["now"] = "2026-10-26T02:00:00Z"
    module.sweep_all()
    assert runs.get("run-1", tenant_id="t-1").status is RunStatus.AWAITING_INPUT
    assert [p["due_at"] for p in _pointers(table, fr.DUE_RECONCILE_PK)] == ["2026-10-29T00:00:00Z"]


def test_reconciliation_closes_an_open_action_of_a_finished_run_A18(job):
    module, clock, table, counted = job
    from domain.models import ActionStatus, RunStatus
    from test_due_pointers import _action

    fr.RunRepository(table=table).put(
        _run(status=RunStatus.FAILED, ended_at="2026-10-25T00:05:00Z")
    )
    fr.ActionRepository(table=table).put_action(_action(status=ActionStatus.AUTHORIZED))
    clock["now"] = "2026-10-26T00:00:01Z"
    module.sweep_all()
    action = fr.ActionRepository(table=table).get_by_id("t-1", "act-1")
    assert action.status is ActionStatus.CANCELLED and action.outcome_detail == "no-terminal-record"
    assert ("MissingTerminalRecords", 1, {"Target": "action"}) in counted


def test_a_catalogue_metric_carries_only_its_catalogue_dimensions(aws, capsys, monkeypatch):
    """Powertools adds a ``service`` dimension, which would stop the
    MissingTerminalRecords datapoints matching the alarm's ``Target`` dimension."""
    import json

    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "agents-expiry-job")
    spec = importlib.util.spec_from_file_location(
        "agents_expiry_job_handler_emf", _WORKER / "handler.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(_WORKER))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(_WORKER))
    module._count("MissingTerminalRecords", 2, Target="run")
    (line,) = [json.loads(x) for x in capsys.readouterr().out.splitlines() if '"_aws"' in x]
    (directive,) = line["_aws"]["CloudWatchMetrics"]
    assert directive["Namespace"] == "MediaLake/Agents"
    assert directive["Dimensions"] == [["Target"]]
    assert line["Target"] == "run" and line["MissingTerminalRecords"] == 2
