"""Agent Fabric — InterruptService (pause, resume, expiry).

A pure domain service for the pause record. It resolves each run
kind's one approver rule, computes the 24h/72h expiry bounded by a
task's callbackDeadline, opens an interrupt and moves its status only
through ``state_machines.advance_interrupt``, expires an unanswered interrupt
and cancels its run, resumes from the bottom of a relay chain up,
gives the two unattended / high-cost-start answers,
keeps a chat run answered-but-not-resumed paused until its expiry sweeps it,
abandons an interrupt still open when its run ends,
and computes the notified users with the 50-user cap.

Design: repositories, the clock, the notifier, the resume port and the teams
member source are injected. Zero boto3, zero I/O — the caller persists the
mutated rows in its transaction. Only people decide (the people-only rule is
ActionService's).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from .errors import FabricError, FabricErrorCode
from .models import (
    FabricErrorCode as _FabricErrorCode,  # noqa: F401  re-export for callers
)
from .models import (
    InterruptKind,
    InterruptStatus,
    RunInterrupt,
    RunKind,
)
from .state_machines import advance_interrupt

# Approver teams expand to at most 50 recipients.
_MAX_NOTIFY_USERS = 50

# The two waits.
_CHAT_EXTERNAL_WAIT_HOURS = 24
_TASK_WAIT_HOURS = 72

# The terminal reason an expired interrupt gives its run, by kind.
_EXPIRY_REASON: dict[InterruptKind, str] = {
    InterruptKind.APPROVAL: "approval-expired",
    InterruptKind.INPUT: "input-expired",
    InterruptKind.AUTHORIZATION: "authorization-expired",
}


@runtime_checkable
class Clock(Protocol):
    def now_iso(self) -> str: ...


@runtime_checkable
class InterruptRepository(Protocol):
    def put(self, interrupt: RunInterrupt) -> None: ...


@runtime_checkable
class Notifier(Protocol):
    """The notifications bridge port."""

    def interrupt_opened(self, interrupt: RunInterrupt) -> None: ...


@runtime_checkable
class ResumePort(Protocol):
    """The resume port: the browser for chat, the worker otherwise."""

    def resume(self, run_id: str, *, via: str) -> None: ...


@runtime_checkable
class TeamsMemberSource(Protocol):
    """The teams domain's member route."""

    def members(self, team_id: str) -> list[str]: ...


class ExpiryOutcome:
    """What an expiry/abandon/resume-sweep means for the run and interrupt.

    ``run_terminal_reason`` is the reason to cancel the run with, or ``None``
    when only the action expires (a direct call on an external run).
    ``interrupt_status`` is the interrupt's new status name.
    """

    __slots__ = ("run_terminal_reason", "interrupt_status")

    def __init__(self, run_terminal_reason: str | None, interrupt_status: str) -> None:
        self.run_terminal_reason = run_terminal_reason
        self.interrupt_status = interrupt_status


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _fmt(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _iso_lt(a: str, b: str) -> bool:
    return a.replace("Z", "+00:00") < b.replace("Z", "+00:00")


class InterruptService:
    """The pause record service."""

    def __init__(
        self,
        *,
        repo: InterruptRepository,
        clock: Clock,
        notifier: Notifier,
        resume_port: ResumePort,
        teams: TeamsMemberSource,
    ) -> None:
        self._repo = repo
        self._clock = clock
        self._notifier = notifier
        self._resume = resume_port
        self._teams = teams

    # ---------------------------------------------------------------- approver rule
    def approver_rule(
        self,
        run,
        *,
        triggered_by_can_approve: bool = False,
        unattended_approver_team_ids: list[str] | None = None,
    ) -> dict:
        """Resolve a run kind's one approver rule.

        Chat/external: the run's actor. Child: the root run's approver (relayed
        up the chain). Task: ``triggeredBy`` when present and still holding
        ``agents.actions:approve`` (the caller decides that), otherwise the
        tenant's ``unattendedApproverTeamIds``.
        """
        if run.kind in (RunKind.CHAT, RunKind.EXTERNAL):
            return {"rule": "actor", "userId": run.actor.get("id"), "teamIds": []}
        if run.kind is RunKind.CHILD:
            return {"rule": "root-approver", "userId": None, "teamIds": []}
        # Task run.
        triggered_by = (run.task or {}).get("triggered_by")
        if triggered_by is not None and triggered_by_can_approve:
            return {"rule": "task-approver", "userId": triggered_by, "teamIds": []}
        return {
            "rule": "task-approver",
            "userId": None,
            "teamIds": list(unattended_approver_team_ids or []),
        }

    # ---------------------------------------------------------------- expiry
    def compute_expiry(self, run, *, opened_at: str) -> str:
        """24 hours under a chat/external root, 72 under a task root.

        Never later than a task run's ``callbackDeadline``.
        """
        opened = _parse(opened_at)
        if run.root_run_kind is RunKind.TASK:
            expires = opened + timedelta(hours=_TASK_WAIT_HOURS)
            deadline = (run.task or {}).get("callback_deadline")
            if deadline is not None and _iso_lt(deadline, _fmt(expires)):
                return deadline
            return _fmt(expires)
        return _fmt(opened + timedelta(hours=_CHAT_EXTERNAL_WAIT_HOURS))

    # ---------------------------------------------------------------- open
    def open_interrupt(
        self,
        *,
        run,
        interrupt_id: str,
        kind: InterruptKind,
        message: str,
        action_id: str | None = None,
        attempt_id: str | None = None,
        tool_call_id: str | None = None,
        response_schema: dict | None = None,
        on_external_run: bool = False,
        relayed_from: dict | None = None,
        approver_rule: dict | None = None,
        notify_user_ids: list[str] | None = None,
        notify_truncated: bool = False,
        ui_base_url: str = "",
    ) -> RunInterrupt:
        """Open one pause record.

        Emits ``AgentInterruptOpened`` unless this is a relayed copy.
        The url is the Media Lake interrupt page only, with no token.
        """
        opened_at = self._clock.now_iso()
        interrupt = RunInterrupt(
            interrupt_id=interrupt_id,
            tenant_id=run.tenant_id,
            run_id=run.run_id,
            root_run_id=run.root_run_id,
            kind=kind,
            tool_call_id=tool_call_id,
            action_id=action_id,
            attempt_id=attempt_id,
            message=message,
            response_schema=response_schema,
            url=f"{ui_base_url}/interrupts/{interrupt_id}",
            approver_rule=approver_rule or self.approver_rule(run),
            notify_user_ids=notify_user_ids or [],
            notify_truncated=notify_truncated,
            on_external_run=on_external_run,
            relayed_from=relayed_from,
            opened_at=opened_at,
            expires_at=self.compute_expiry(run, opened_at=opened_at),
            status=InterruptStatus.OPEN,
        )
        self._repo.put(interrupt)
        # A relayed copy sends no second notification.
        if relayed_from is None:
            self._notifier.interrupt_opened(interrupt)
        return interrupt

    def open_high_cost_start_interrupt(
        self,
        *,
        run,
        action_id: str,
        message: str,
        triggered_by_can_approve: bool = False,
        unattended_approver_team_ids: list[str] | None = None,
        ui_base_url: str = "",
    ) -> RunInterrupt:
        """Open a high-cost start's approval interrupt.

        The ``interruptId`` is the run-start action's id, there is no tool call,
        and it is open from the moment the run is created in awaiting-approval.
        """
        rule = self.approver_rule(
            run,
            triggered_by_can_approve=triggered_by_can_approve,
            unattended_approver_team_ids=unattended_approver_team_ids,
        )
        return self.open_interrupt(
            run=run,
            interrupt_id=action_id,
            kind=InterruptKind.APPROVAL,
            action_id=action_id,
            message=message,
            tool_call_id=None,
            approver_rule=rule,
            ui_base_url=ui_base_url,
        )

    # ---------------------------------------------------------------- answer
    def answer(self, interrupt: RunInterrupt, *, outcome: str, answered_by: str) -> RunInterrupt:
        """Answer an open interrupt.

        Only an open interrupt can be answered; a resolved one is refused with
        INTERRUPT_NOT_OPEN. An expired one surfaces APPROVAL_EXPIRED.
        """
        if interrupt.status is InterruptStatus.EXPIRED:
            raise FabricError(
                FabricErrorCode.APPROVAL_EXPIRED,
                "the interrupt expired",
            )
        interrupt.status = advance_interrupt(interrupt.status, InterruptStatus.ANSWERED)
        interrupt.outcome = outcome  # type: ignore[assignment]
        interrupt.answered_by = answered_by
        interrupt.resolved_at = self._clock.now_iso()
        self._repo.put(interrupt)
        return interrupt

    # ---------------------------------------------------------------- resume
    def resume(self, run) -> None:
        """Resume one run.

        A JWT-inbound chat run is resumed by the browser (``run-input``); every
        other run by the resume worker (``resume-worker``).
        """
        via = "run-input" if run.kind is RunKind.CHAT else "resume-worker"
        self._resume.resume(run.run_id, via=via)

    def resume_chain(self, chain: list) -> None:
        """Resume a relay chain from the bottom up.

        ``chain`` is ordered child-first; each run is resumed by its own route.
        """
        for run in chain:
            self.resume(run)

    # ---------------------------------------------------------------- expiry sweep
    def expire_if_due(self, interrupt: RunInterrupt) -> ExpiryOutcome | None:
        """Expire an open interrupt past its ``expiresAt``.

        An answered interrupt never expires -> returns None. An open
        one not yet past expiry -> None. Otherwise it is marked expired; the run
        is cancelled with the kind's reason, unless the interrupt is on an
        external run for a direct call, when only the action expires.
        """
        if interrupt.status is not InterruptStatus.OPEN:
            return None
        if _iso_lt(self._clock.now_iso(), interrupt.expires_at):
            return None
        interrupt.status = advance_interrupt(interrupt.status, InterruptStatus.EXPIRED)
        interrupt.resolved_at = self._clock.now_iso()
        self._repo.put(interrupt)
        if interrupt.on_external_run:
            return ExpiryOutcome(None, "expired")
        return ExpiryOutcome(_EXPIRY_REASON[interrupt.kind], "expired")

    def sweep_answered_not_resumed(self, interrupt: RunInterrupt) -> ExpiryOutcome | None:
        """Cancel a chat run answered but not resumed by ``expiresAt``.

        The interrupt stays ``answered`` and no second resolution is emitted;
        only the run is cancelled, with reason ``resume-expired``.
        """
        if interrupt.status is not InterruptStatus.ANSWERED:
            return None
        if _iso_lt(self._clock.now_iso(), interrupt.expires_at):
            return None
        return ExpiryOutcome("resume-expired", "answered")

    # ---------------------------------------------------------------- abandon
    def abandon_on_run_end(self, interrupt: RunInterrupt) -> ExpiryOutcome:
        """Abandon an interrupt still open when its run ends.

        A resolved interrupt is refused by the state machine
        (INTERRUPT_NOT_OPEN): an expired one is expired, not abandoned,
        an answered one stays answered.
        """
        interrupt.status = advance_interrupt(interrupt.status, InterruptStatus.ABANDONED)
        interrupt.resolved_at = self._clock.now_iso()
        self._repo.put(interrupt)
        return ExpiryOutcome(None, "abandoned")

    # ---------------------------------------------------------------- unattended
    def unattended_answer(
        self,
        run,
        kind: InterruptKind,
        *,
        pause_on_unattended: bool,
    ):
        """The fixed answer for a task/child run with pauseOnUnattended off.

        Returns the model-facing error code for an approval or authorization
        need, the literal ``"partial"`` for an input need (the run ends
        partial), or ``None`` when the run still pauses (the flag is on, or it
        is a chat run, which is never affected).
        """
        if pause_on_unattended:
            return None
        if run.kind not in (RunKind.TASK, RunKind.CHILD):
            return None  # chat runs are not affected
        if kind is InterruptKind.APPROVAL:
            return FabricErrorCode.APPROVAL_REQUIRED
        if kind is InterruptKind.AUTHORIZATION:
            return FabricErrorCode.AUTHORIZATION_REQUIRED
        return "partial"

    def high_cost_child_answer(self, *, pause_on_unattended: bool):
        """A high-cost child's one answer with pauseOnUnattended off.

        Refused with APPROVAL_REQUIRED whatever its root; no child is created.
        A high-cost task start, by contrast, still waits (open its interrupt).
        """
        if pause_on_unattended:
            return None
        return FabricErrorCode.APPROVAL_REQUIRED

    # ---------------------------------------------------------------- notify
    def compute_recipients(
        self,
        *,
        root_run_kind: RunKind,
        approver_rule: dict,
    ) -> tuple[list[str], bool]:
        """Compute the notified users and the truncation flag.

        A chat-rooted interrupt notifies nobody. A named approver user
        is the only recipient. Approver teams are expanded through the member
        route in team order, de-duplicated, and capped at 50. A failed
        member lookup never blocks the pause — that team is skipped.
        """
        if root_run_kind not in (RunKind.TASK, RunKind.EXTERNAL):
            return [], False

        user_id = approver_rule.get("userId")
        if user_id is not None:
            return [user_id], False

        ordered: list[str] = []
        seen: set[str] = set()
        for team_id in approver_rule.get("teamIds", []):
            try:
                members = self._teams.members(team_id)
            except Exception:
                # A failed lookup never blocks the pause.
                continue
            for uid in members:
                if uid not in seen:
                    seen.add(uid)
                    ordered.append(uid)

        if len(ordered) > _MAX_NOTIFY_USERS:
            return ordered[:_MAX_NOTIFY_USERS], True
        return ordered, False
