"""InterruptService (tests first).

Pure domain service for pause, resume and expiry: each run kind has one
approver rule, an interrupt waits 24 hours under a chat/external root
and 72 hours under a task root, an unanswered interrupt expires and
cancels its run, a decision resumes from the bottom of a chain up, with pauseOnUnattended off task/child runs never pause and the
two high-cost starts have one fixed answer each, a high-cost start opens
and waits on its own interrupt, a chat run answered while no browser
is attached waits and is cancelled if not resumed by expiry , an interrupt still open when its run ends is abandoned,
and only interrupts nobody watches live are notified, to at most 50 users.

Every status move goes through ``state_machines.advance_interrupt``.

Tests first per the custom Testing Contract.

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

from domain import interrupts as it  # noqa: E402
from domain import models as m  # noqa: E402
from domain.errors import FabricError, FabricErrorCode  # noqa: E402

# ----------------------------------------------------------------------------
# Fakes — a frozen clock, a run/interrupt repo, a notifier, a resume port and
# a teams member source.
# ----------------------------------------------------------------------------

_OPENED = "2026-10-25T20:00:00Z"
_PLUS_24H = "2026-10-26T20:00:00Z"
_PLUS_72H = "2026-10-28T20:00:00Z"


class FakeClock:
    def __init__(self, now: str = _OPENED) -> None:
        self._now = now

    def now_iso(self) -> str:
        return self._now

    def plus_hours(self, iso: str, hours: int) -> str:
        from datetime import datetime, timedelta

        base = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return (base + timedelta(hours=hours)).isoformat().replace("+00:00", "Z")

    def set(self, value: str) -> None:
        self._now = value


class FakeNotifier:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def interrupt_opened(self, interrupt: m.RunInterrupt) -> None:
        self.events.append({"type": "AgentInterruptOpened", "interrupt_id": interrupt.interrupt_id})


class FakeResumePort:
    def __init__(self) -> None:
        self.resumed: list[tuple[str, str]] = []  # (run_id, via)

    def resume(self, run_id: str, *, via: str) -> None:
        self.resumed.append((run_id, via))


class FakeTeams:
    """Returns member user ids per team; a team id of 'boom' raises."""

    def __init__(self, members: dict[str, list[str]]) -> None:
        self._members = members

    def members(self, team_id: str) -> list[str]:
        if team_id == "boom":
            raise RuntimeError("teams lookup failed")
        return list(self._members.get(team_id, []))


class FakeInterruptRepo:
    def __init__(self) -> None:
        self.interrupts: dict[str, m.RunInterrupt] = {}

    def put(self, interrupt: m.RunInterrupt) -> None:
        self.interrupts[interrupt.interrupt_id] = interrupt

    def get(self, interrupt_id: str) -> m.RunInterrupt | None:
        return self.interrupts.get(interrupt_id)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def repo() -> FakeInterruptRepo:
    return FakeInterruptRepo()


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
def resume_port() -> FakeResumePort:
    return FakeResumePort()


def _service(repo, clock, notifier, resume_port, teams=None) -> it.InterruptService:
    return it.InterruptService(
        repo=repo,
        clock=clock,
        notifier=notifier,
        resume_port=resume_port,
        teams=teams or FakeTeams({}),
    )


def _run(**over) -> m.Run:
    base = {
        "run_id": "run-1",
        "tenant_id": "t1",
        "kind": m.RunKind.CHAT,
        "actor": {"type": "user", "id": "u1"},
        "root_run_id": "run-1",
        "root_run_kind": m.RunKind.CHAT,
        "remaining_delegation_depth": 3,
        "policy_snapshot_id": "pol-1",
        "cap": {},
        "teams": {},
        "memory_enabled": True,
        "trace_id": "tr-1",
        "correlation_id": "co-1",
        "expires_at": _PLUS_24H,
        "started_at": _OPENED,
    }
    base.update(over)
    return m.Run(**base)


# ----------------------------------------------------------------------------
# Each run kind has one approver rule.
# ----------------------------------------------------------------------------
def test_approver_rule_BR10_2(repo, clock, notifier, resume_port):
    svc = _service(repo, clock, notifier, resume_port)

    # Chat run: the run's actor.
    chat = _run(kind=m.RunKind.CHAT, actor={"type": "user", "id": "u1"})
    rule = svc.approver_rule(chat)
    assert rule == {"rule": "actor", "userId": "u1", "teamIds": []}

    # External run: the run's actor, too.
    ext = _run(
        kind=m.RunKind.EXTERNAL,
        root_run_kind=m.RunKind.EXTERNAL,
        actor={"type": "user", "id": "u2"},
    )
    assert svc.approver_rule(ext) == {"rule": "actor", "userId": "u2", "teamIds": []}

    # Child run: the approver of its ROOT run (relayed up the chain).
    child = _run(
        kind=m.RunKind.CHILD,
        root_run_id="root-1",
        root_run_kind=m.RunKind.CHAT,
        actor={"type": "user", "id": "u9"},
    )
    assert svc.approver_rule(child) == {"rule": "root-approver", "userId": None, "teamIds": []}

    # Task run with triggeredBy who holds agents.actions:approve: that user.
    task = _run(
        kind=m.RunKind.TASK,
        root_run_kind=m.RunKind.TASK,
        actor={"type": "pipeline", "id": "pl1"},
        task={"triggered_by": "u5"},
    )
    rule_t = svc.approver_rule(
        task,
        triggered_by_can_approve=True,
        unattended_approver_team_ids=["team-a"],
    )
    assert rule_t == {"rule": "task-approver", "userId": "u5", "teamIds": []}

    # Task run whose triggeredBy cannot approve (or is absent): the unattended
    # approver teams.
    rule_t2 = svc.approver_rule(
        task,
        triggered_by_can_approve=False,
        unattended_approver_team_ids=["team-a", "team-b"],
    )
    assert rule_t2 == {"rule": "task-approver", "userId": None, "teamIds": ["team-a", "team-b"]}


# ----------------------------------------------------------------------------
# 24h/72h waits and expiry.
# ----------------------------------------------------------------------------
def test_24h_72h_waits_and_expiry(repo, clock, notifier, resume_port):
    svc = _service(repo, clock, notifier, resume_port)

    # Chat root -> 24 hours.
    chat = _run(kind=m.RunKind.CHAT, root_run_kind=m.RunKind.CHAT)
    assert svc.compute_expiry(chat, opened_at=_OPENED) == _PLUS_24H
    # External root -> 24 hours.
    ext = _run(kind=m.RunKind.EXTERNAL, root_run_kind=m.RunKind.EXTERNAL)
    assert svc.compute_expiry(ext, opened_at=_OPENED) == _PLUS_24H
    # Task root -> 72 hours.
    task = _run(kind=m.RunKind.TASK, root_run_kind=m.RunKind.TASK)
    assert svc.compute_expiry(task, opened_at=_OPENED) == _PLUS_72H
    # Task root never later than callbackDeadline.
    deadline = "2026-10-27T00:00:00Z"
    task_cb = _run(
        kind=m.RunKind.TASK, root_run_kind=m.RunKind.TASK, task={"callback_deadline": deadline}
    )
    assert svc.compute_expiry(task_cb, opened_at=_OPENED) == deadline

    # open + expire: an open interrupt past expiresAt expires, marks its
    # approval expired and cancels the run with reason approval-expired.
    interrupt = svc.open_interrupt(
        run=chat,
        interrupt_id="int-1",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-1",
        message="approve the delete",
    )
    assert interrupt.status is m.InterruptStatus.OPEN
    assert interrupt.expires_at == _PLUS_24H

    # Not yet past expiry -> nothing happens.
    clock.set(_OPENED)
    assert svc.expire_if_due(interrupt) is None

    # Past expiry -> expired, run cancelled with approval-expired.
    clock.set("2026-10-27T00:00:00Z")
    outcome = svc.expire_if_due(interrupt)
    assert interrupt.status is m.InterruptStatus.EXPIRED
    assert outcome is not None
    assert outcome.run_terminal_reason == "approval-expired"
    assert outcome.interrupt_status == "expired"

    # input-kind and authorization-kind expiry reasons differ.
    clock.set(_OPENED)
    inp = svc.open_interrupt(
        run=chat,
        interrupt_id="int-2",
        kind=m.InterruptKind.INPUT,
        message="need input",
    )
    clock.set("2026-10-27T00:00:00Z")
    out_inp = svc.expire_if_due(inp)
    assert out_inp.run_terminal_reason == "input-expired"

    clock.set(_OPENED)
    auth = svc.open_interrupt(
        run=chat,
        interrupt_id="int-3",
        kind=m.InterruptKind.AUTHORIZATION,
        attempt_id="att-1",
        message="authorize",
    )
    clock.set("2026-10-27T00:00:00Z")
    out_auth = svc.expire_if_due(auth)
    assert out_auth.run_terminal_reason == "authorization-expired"

    # An interrupt opened on an external run itself (a direct call) expires only
    # its action; the external run stays open.
    clock.set(_OPENED)
    ext_direct = svc.open_interrupt(
        run=ext,
        interrupt_id="int-4",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-4",
        message="direct call approval",
        on_external_run=True,
    )
    clock.set("2026-10-27T00:00:00Z")
    out_ext = svc.expire_if_due(ext_direct)
    assert out_ext.interrupt_status == "expired"
    assert out_ext.run_terminal_reason is None  # external run not cancelled

    # A later answer on an expired interrupt is refused with APPROVAL_EXPIRED.
    with pytest.raises(FabricError) as exc:
        svc.answer(interrupt, outcome="approved", answered_by="u1")
    assert exc.value.code in (FabricErrorCode.APPROVAL_EXPIRED, FabricErrorCode.INTERRUPT_NOT_OPEN)


# ----------------------------------------------------------------------------
# Resume from the bottom of a chain up.
# ----------------------------------------------------------------------------
def test_resume_BR10_7(repo, clock, notifier, resume_port):
    svc = _service(repo, clock, notifier, resume_port)

    # A JWT-inbound chat run is resumed by the browser (run-input).
    chat = _run(kind=m.RunKind.CHAT, root_run_kind=m.RunKind.CHAT)
    chat_int = svc.open_interrupt(
        run=chat,
        interrupt_id="int-c",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-c",
        message="x",
    )
    svc.answer(chat_int, outcome="approved", answered_by="u1")
    assert chat_int.status is m.InterruptStatus.ANSWERED
    svc.resume(chat)
    assert ("run-1", "run-input") in resume_port.resumed

    # Any other run is resumed by the resume worker (resume-worker).
    task = _run(run_id="run-2", kind=m.RunKind.TASK, root_run_kind=m.RunKind.TASK)
    task_int = svc.open_interrupt(
        run=task,
        interrupt_id="int-t",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-t",
        message="x",
    )
    svc.answer(task_int, outcome="approved", answered_by="u5")
    svc.resume(task)
    assert ("run-2", "resume-worker") in resume_port.resumed

    # A relayed chain resumes child first, then parent. The service is
    # asked to resume a chain from the bottom up.
    child = _run(
        run_id="child-1", kind=m.RunKind.CHILD, root_run_id="parent-1", root_run_kind=m.RunKind.CHAT
    )
    parent = _run(run_id="parent-1", kind=m.RunKind.CHAT, root_run_kind=m.RunKind.CHAT)
    resume_port.resumed.clear()
    svc.resume_chain([child, parent])
    assert [r for r, _ in resume_port.resumed] == ["child-1", "parent-1"]


# ----------------------------------------------------------------------------
# Unattended runs and high-cost starts.
# ----------------------------------------------------------------------------
def test_unattended_and_high_cost(repo, clock, notifier, resume_port):
    svc = _service(repo, clock, notifier, resume_port)

    # With pauseOnUnattended off, a task/child run never pauses: an approval
    # need returns APPROVAL_REQUIRED, authorization AUTHORIZATION_REQUIRED, and
    # an input need ends the run partial.
    task = _run(kind=m.RunKind.TASK, root_run_kind=m.RunKind.TASK)
    assert (
        svc.unattended_answer(task, m.InterruptKind.APPROVAL, pause_on_unattended=False)
        == m.FabricErrorCode.APPROVAL_REQUIRED
    )
    assert (
        svc.unattended_answer(task, m.InterruptKind.AUTHORIZATION, pause_on_unattended=False)
        == m.FabricErrorCode.AUTHORIZATION_REQUIRED
    )
    # Input ends the run partial, not an error code.
    assert (
        svc.unattended_answer(task, m.InterruptKind.INPUT, pause_on_unattended=False) == "partial"
    )

    # A chat run is not affected: it still pauses even with the flag off.
    chat = _run(kind=m.RunKind.CHAT, root_run_kind=m.RunKind.CHAT)
    assert svc.unattended_answer(chat, m.InterruptKind.APPROVAL, pause_on_unattended=False) is None

    # A high-cost CHILD start with pauseOnUnattended off is refused with
    # APPROVAL_REQUIRED whatever its root; no child is created.
    assert (
        svc.high_cost_child_answer(pause_on_unattended=False) == m.FabricErrorCode.APPROVAL_REQUIRED
    )

    # A high-cost START (run/task) opens an approval interrupt whose id IS the
    # action id, creating the run in awaiting-approval. The interrupt
    # is open from creation and AgentInterruptOpened is emitted (for a
    # task root).
    hc_task = _run(
        kind=m.RunKind.TASK, root_run_kind=m.RunKind.TASK, status=m.RunStatus.AWAITING_APPROVAL
    )
    hc = svc.open_high_cost_start_interrupt(
        run=hc_task,
        action_id="hc-act-1",
        message="high-cost task start",
        triggered_by_can_approve=True,
        unattended_approver_team_ids=[],
    )
    assert hc.interrupt_id == "hc-act-1"
    assert hc.action_id == "hc-act-1"
    assert hc.kind is m.InterruptKind.APPROVAL
    assert hc.tool_call_id is None  # a high-cost start has no tool call
    assert hc.status is m.InterruptStatus.OPEN
    assert any(e["interrupt_id"] == "hc-act-1" for e in notifier.events)


# ----------------------------------------------------------------------------
# A chat run answered but not resumed in time.
# ----------------------------------------------------------------------------
def test_answered_chat_run(repo, clock, notifier, resume_port):
    svc = _service(repo, clock, notifier, resume_port)
    chat = _run(kind=m.RunKind.CHAT, root_run_kind=m.RunKind.CHAT)
    interrupt = svc.open_interrupt(
        run=chat,
        interrupt_id="int-a",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-a",
        message="x",
    )
    # Answered on the interrupt page while no browser is attached: the
    # interrupt is answered, but the run stays paused and openInterruptId still
    # names it.
    svc.answer(interrupt, outcome="approved", answered_by="u1")
    assert interrupt.status is m.InterruptStatus.ANSWERED

    # An answered interrupt never expires. Instead, a run answered but
    # not resumed by expiresAt is cancelled with reason resume-expired.
    clock.set("2026-10-27T00:00:00Z")
    # expire_if_due must NOT re-resolve an answered interrupt.
    assert svc.expire_if_due(interrupt) is None
    assert interrupt.status is m.InterruptStatus.ANSWERED

    outcome = svc.sweep_answered_not_resumed(interrupt)
    assert outcome is not None
    assert outcome.run_terminal_reason == "resume-expired"
    # The interrupt stays answered; no second resolution.
    assert interrupt.status is m.InterruptStatus.ANSWERED


# ----------------------------------------------------------------------------
# An interrupt still open when its run ends is abandoned.
# ----------------------------------------------------------------------------
def test_abandoned_interrupt(repo, clock, notifier, resume_port):
    svc = _service(repo, clock, notifier, resume_port)
    chat = _run(kind=m.RunKind.CHAT, root_run_kind=m.RunKind.CHAT)
    interrupt = svc.open_interrupt(
        run=chat,
        interrupt_id="int-b",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-b",
        message="x",
    )
    # The run ends while the interrupt is open -> abandoned, with resolvedAt, and
    # AgentInterruptResolved(status=abandoned) is emitted.
    result = svc.abandon_on_run_end(interrupt)
    assert interrupt.status is m.InterruptStatus.ABANDONED
    assert interrupt.resolved_at == _OPENED
    assert result.interrupt_status == "abandoned"

    # A later answer gets 409 INTERRUPT_NOT_OPEN.
    with pytest.raises(FabricError) as exc:
        svc.answer(interrupt, outcome="approved", answered_by="u1")
    assert exc.value.code == FabricErrorCode.INTERRUPT_NOT_OPEN

    # An expired interrupt is NOT abandoned — abandon refuses a resolved one.
    expired = svc.open_interrupt(
        run=chat,
        interrupt_id="int-e",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-e",
        message="x",
    )
    clock.set("2026-10-27T00:00:00Z")
    svc.expire_if_due(expired)
    with pytest.raises(FabricError):
        svc.abandon_on_run_end(expired)


# ----------------------------------------------------------------------------
# Who is notified and the 50-user cap.
# ----------------------------------------------------------------------------
def test_notified_users_50_cap_BR11(repo, clock, notifier, resume_port):
    # A chat-rooted interrupt notifies nobody.
    svc_chat = _service(repo, clock, notifier, resume_port, teams=FakeTeams({}))
    recipients, truncated = svc_chat.compute_recipients(
        root_run_kind=m.RunKind.CHAT,
        approver_rule={"rule": "actor", "userId": "u1", "teamIds": []},
    )
    assert recipients == []
    assert truncated is False

    # A named approver user is the only recipient (task root).
    recipients, truncated = svc_chat.compute_recipients(
        root_run_kind=m.RunKind.TASK,
        approver_rule={"rule": "task-approver", "userId": "u5", "teamIds": []},
    )
    assert recipients == ["u5"]
    assert truncated is False

    # Teams are expanded in order, de-duplicated, first 50 kept.
    big_team = [f"u{i}" for i in range(60)]
    teams = FakeTeams({"team-a": ["u5", "u6"], "team-b": ["u6", "u7"], "team-big": big_team})
    svc_teams = _service(repo, clock, notifier, resume_port, teams=teams)
    recipients, truncated = svc_teams.compute_recipients(
        root_run_kind=m.RunKind.TASK,
        approver_rule={"rule": "task-approver", "userId": None, "teamIds": ["team-a", "team-b"]},
    )
    assert recipients == ["u5", "u6", "u7"]  # de-duplicated, team order
    assert truncated is False

    # More than 50 qualify -> only 50, notifyTruncated set.
    recipients, truncated = svc_teams.compute_recipients(
        root_run_kind=m.RunKind.TASK,
        approver_rule={"rule": "task-approver", "userId": None, "teamIds": ["team-big"]},
    )
    assert len(recipients) == 50
    assert truncated is True

    # A failed member lookup never blocks the pause: that team is
    # skipped, the others still notified.
    teams_boom = FakeTeams({"team-a": ["u5"]})
    svc_boom = _service(repo, clock, notifier, resume_port, teams=teams_boom)
    recipients, truncated = svc_boom.compute_recipients(
        root_run_kind=m.RunKind.TASK,
        approver_rule={"rule": "task-approver", "userId": None, "teamIds": ["boom", "team-a"]},
    )
    assert recipients == ["u5"]

    # A relayed interrupt sends no second AgentInterruptOpened.
    before = len(notifier.events)
    relayed = _run(kind=m.RunKind.CHILD, root_run_id="root-1", root_run_kind=m.RunKind.TASK)
    svc_teams.open_interrupt(
        run=relayed,
        interrupt_id="int-relay",
        kind=m.InterruptKind.APPROVAL,
        action_id="child-act",
        message="relayed",
        relayed_from={"runId": "child-1", "interruptId": "child-int"},
    )
    assert len(notifier.events) == before  # no notification for a relayed copy

    # The interrupt's url is the Media Lake interrupt page only, no token.
    task = _run(kind=m.RunKind.TASK, root_run_kind=m.RunKind.TASK)
    interrupt = svc_teams.open_interrupt(
        run=task,
        interrupt_id="int-url",
        kind=m.InterruptKind.APPROVAL,
        action_id="int-url",
        message="x",
        ui_base_url="https://app.example.com",
    )
    assert interrupt.url == "https://app.example.com/interrupts/int-url"
    assert "token" not in interrupt.url
