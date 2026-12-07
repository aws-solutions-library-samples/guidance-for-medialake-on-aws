"""RunService terminal status, deadlines and cancel cascade (tests first).

Plan group: 'one terminal status, active-time deadlines, cancel and its cascade
and reasons, and what cancel does to actions'. The
rules: exactly one terminal status, written once; active-time
deadlines; the cancel cascade, its reasons and effect on actions; and
ingest moving starting -> running. Named ``_BR7_6`` in the detail doc.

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
from runs_fakes import (  # noqa: E402
    build_service,
    chat_start_request,
    ingest_batch,
)


def test_one_terminal_status_BR7_6():
    """A run ends in exactly one terminal status, written once; a second
    terminal write, or any later cancel/ingest, is refused RUN_NOT_OPEN."""
    svc, deps = build_service()
    rid = svc.start_run(chat_start_request()).run_id
    # The first batch moves it to running; only a running run completes.
    svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted"))

    svc.end_run(rid, status=m.TerminalStatus.COMPLETED, reason=None)
    run = deps.runs.get(rid)
    assert run.status == m.RunStatus.COMPLETED
    assert run.ended_at is not None

    # A second terminal write is refused and the first stands.
    with pytest.raises(FabricError) as ei:
        svc.end_run(rid, status=m.TerminalStatus.FAILED, reason="limit-exceeded")
    assert ei.value.code == FabricErrorCode.RUN_NOT_OPEN
    assert deps.runs.get(rid).status == m.RunStatus.COMPLETED

    # A cancel of a terminal run is refused too.
    with pytest.raises(FabricError) as ei2:
        svc.cancel_run(rid, actor_id="u-1")
    assert ei2.value.code == FabricErrorCode.RUN_NOT_OPEN


def test_active_time_deadlines():
    """At start deadline = start + budget; a pause then resume moves the
    deadline forward by the paused time; a call past the deadline is refused."""
    svc, deps = build_service(now="2026-10-25T00:00:00Z", chat_max_duration_seconds=300)
    rid = svc.start_run(chat_start_request()).run_id

    run = deps.runs.get(rid)
    assert run.active_time_budget_seconds == 300
    assert run.deadline == "2026-10-25T00:05:00Z"  # start + 300s

    # Move the run to running (first RunStarted batch) before it pauses.
    svc.ingest(rid, ingest_batch(batch_sequence=0, first_type="RunStarted", count=1))

    # Pause at +60s, resume at +180s -> 120s paused -> deadline moves +120s.
    svc.clock.set("2026-10-25T00:01:00Z")
    svc.pause_run(rid, interrupt_expires_at="2026-10-26T00:00:00Z")
    svc.clock.set("2026-10-25T00:03:00Z")
    svc.resume_run(rid)
    assert deps.runs.get(rid).deadline == "2026-10-25T00:07:00Z"

    # A call past the deadline is refused; the run is ended deadline-exceeded.
    svc.clock.set("2026-10-25T00:08:00Z")
    with pytest.raises(FabricError) as ei:
        svc.check_deadline(rid)
    assert ei.value.code == FabricErrorCode.RUN_NOT_OPEN
    ended = deps.runs.get(rid)
    assert ended.status == m.RunStatus.FAILED
    assert ended.terminal_reason == "deadline-exceeded"


def test_cancel_cascade_and_reasons_BR7_7_to_10():
    """Cancel: the actor's run gets 'cancelled'; every open child gets
    'parent-cancelled'; a run that ends stops its proposed/authorized/
    awaiting-approval actions (cancelled), an executing action is left to its
    own outcome; an open interrupt is abandoned."""
    svc, deps = build_service()
    root = svc.start_run(chat_start_request()).run_id
    child = svc.open_child(parent_run_id=root)
    grandchild = svc.open_child(parent_run_id=child)

    # Actions on the root run in every pre-terminal phase.
    a_proposed = svc.record_action(root, status=m.ActionStatus.PROPOSED)
    a_authorized = svc.record_action(root, status=m.ActionStatus.AUTHORIZED)
    a_awaiting = svc.record_action(root, status=m.ActionStatus.AWAITING_APPROVAL)
    a_executing = svc.record_action(root, status=m.ActionStatus.EXECUTING)
    an_interrupt = svc.open_interrupt(root, kind=m.InterruptKind.INPUT)

    svc.cancel_run(root, actor_id="u-1")

    # Reasons: the run the cancel acts on keeps 'cancelled'; each open child and
    # descendant gets 'parent-cancelled'.
    assert deps.runs.get(root).terminal_reason == "cancelled"
    assert deps.runs.get(child).terminal_reason == "parent-cancelled"
    assert deps.runs.get(grandchild).terminal_reason == "parent-cancelled"
    assert deps.runs.get(child).status == m.RunStatus.CANCELLED

    # Actions: pre-executing end cancelled; awaiting-approval also expires its
    # approval; the executing one is untouched.
    assert deps.actions.get(a_proposed).status == m.ActionStatus.CANCELLED
    assert deps.actions.get(a_authorized).status == m.ActionStatus.CANCELLED
    assert deps.actions.get(a_awaiting).status == m.ActionStatus.CANCELLED
    assert deps.actions.get(a_awaiting).approval_status == m.ApprovalStatus.EXPIRED
    assert deps.actions.get(a_executing).status == m.ActionStatus.EXECUTING

    # The open interrupt is abandoned.
    assert deps.interrupts.get(an_interrupt).status == m.InterruptStatus.ABANDONED


def test_expiry_reason_is_kept_once_BR7_9():
    """Each run keeps the first reason the cascade gives it; a run whose own
    interrupt expired gets its expiry reason, not 'parent-cancelled'."""
    svc, deps = build_service()
    rid = svc.start_run(chat_start_request()).run_id
    svc.open_interrupt(rid, kind=m.InterruptKind.APPROVAL)

    svc.expire_run(rid, reason="approval-expired")
    assert deps.runs.get(rid).terminal_reason == "approval-expired"

    # A later cancel cannot overwrite the first reason.
    with pytest.raises(FabricError):
        svc.cancel_run(rid, actor_id="u-1")
    assert deps.runs.get(rid).terminal_reason == "approval-expired"
