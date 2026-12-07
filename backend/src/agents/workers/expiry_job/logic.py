"""Agent Fabric — expiry job worker, pure decision.

Two things in the Fabric expire on a clock rather than an event:

* an **open interrupt** past its ``expiresAt`` — the domain rule
  ``InterruptService.expire_if_due`` marks it expired and names the reason its
  run is cancelled with;
* a **run** whose runtime never started, or never came back after a resume — the
  domain rule ``RunService.sweep_runtime_start`` ends it failed with
  ``runtime-not-started`` / ``runtime-not-resumed`` (the interim 2-minute
  watchdog).

This worker runs on a schedule, scans the candidates and drives those two rules,
so the policy lives in the domain and the worker only orchestrates. The sweeps
are pure here: the candidate lists and the two services are injected, and the
handler owns the Query scans and the persistence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class InterruptSweepPort(Protocol):
    """``InterruptService.expire_if_due``: expire an open, past-due interrupt."""

    def expire_if_due(self, interrupt: Any) -> Any | None: ...


class RunSweepPort(Protocol):
    """``RunService.sweep_runtime_start``: end a run past its runtime watchdog."""

    def sweep_runtime_start(self, run_id: str) -> None: ...


class AnsweredSweepPort(Protocol):
    """``InterruptService.sweep_answered_not_resumed``: cancel an answered run."""

    def sweep_answered_not_resumed(self, interrupt: Any) -> Any | None: ...


class ExecutingActionSweepPort(Protocol):
    """``ActionService.sweep_executing_after_run_end``: end a stuck executing action."""

    def sweep_executing_after_run_end(self, action: Any, *, run_ended_at: str) -> bool: ...


@dataclass
class InterruptSweepResult:
    """What the interrupt sweep expired, and which runs that cancels."""

    expired_interrupt_ids: list[str] = field(default_factory=list)
    #: ``(run_id, terminal_reason)`` for each interrupt whose expiry cancels its
    #: run; an interrupt on an external direct call has no run to cancel.
    runs_to_cancel: list[tuple[str, str]] = field(default_factory=list)
    failed_interrupt_ids: list[str] = field(default_factory=list)


@dataclass
class RunSweepResult:
    """Which runs the runtime-start sweep touched."""

    swept_run_ids: list[str] = field(default_factory=list)
    failed_run_ids: list[str] = field(default_factory=list)


@dataclass
class AnsweredSweepResult:
    """What the answered-not-resumed sweep found.

    Each entry is ``(run_id, terminal_reason)`` for a chat run answered but not
    resumed by ``expiresAt``; the interrupt stays answered and only the run is
    cancelled (``resume-expired``).
    """

    runs_to_cancel: list[tuple[str, str]] = field(default_factory=list)
    failed_interrupt_ids: list[str] = field(default_factory=list)


@dataclass
class ExecutingActionSweepResult:
    """Which executing actions the 15-minute grace sweep ended."""

    swept_action_ids: list[str] = field(default_factory=list)
    failed_action_ids: list[str] = field(default_factory=list)


def sweep_interrupts(
    candidates: list[dict[str, Any]], *, interrupts: InterruptSweepPort
) -> InterruptSweepResult:
    """Expire each past-due open interrupt.

    Drives ``expire_if_due`` per candidate; the domain rule decides whether each
    is actually due (a still-open, not-yet-expired one returns ``None`` and is
    left alone). A candidate that raises is recorded and the sweep continues, so
    one bad row never stalls the whole scan.
    """
    result = InterruptSweepResult()
    for interrupt in candidates:
        interrupt_id = _field(interrupt, "interrupt_id")
        try:
            outcome = interrupts.expire_if_due(interrupt)
        except Exception:  # noqa: BLE001
            result.failed_interrupt_ids.append(interrupt_id)
            continue
        if outcome is None:
            continue
        result.expired_interrupt_ids.append(interrupt_id)
        reason = getattr(outcome, "run_terminal_reason", None)
        run_id = _field(interrupt, "run_id")
        if reason is not None and run_id:
            result.runs_to_cancel.append((run_id, reason))
    return result


def sweep_runtime_starts(candidates: list[dict[str, Any]], *, runs: RunSweepPort) -> RunSweepResult:
    """Drive the runtime-start watchdog for each candidate run.

    ``sweep_runtime_start`` is a no-op for a run not yet past
    ``runtimeExpectedBy`` or no longer in starting/running, so the worker calls
    it for every candidate and lets the domain rule decide. One failing run is
    recorded and the sweep continues.
    """
    result = RunSweepResult()
    for run in candidates:
        run_id = run.get("run_id", "")
        try:
            runs.sweep_runtime_start(run_id)
            result.swept_run_ids.append(run_id)
        except Exception:  # noqa: BLE001
            result.failed_run_ids.append(run_id)
    return result


def sweep_answered_not_resumed(
    candidates: list[Any], *, interrupts: AnsweredSweepPort
) -> AnsweredSweepResult:
    """Cancel chat runs answered but not resumed by their expiry.

    Drives ``sweep_answered_not_resumed`` per candidate interrupt; the domain
    rule returns an outcome only when the interrupt is answered AND past expiry,
    naming the run to cancel with ``resume-expired``. One failing candidate is
    recorded and the sweep continues. Candidates are the full interrupt records
    (the rule reads their status and expiresAt), each exposing ``interrupt_id``
    and ``run_id`` (as attributes or dict keys).
    """
    result = AnsweredSweepResult()
    for interrupt in candidates:
        interrupt_id = _field(interrupt, "interrupt_id")
        try:
            outcome = interrupts.sweep_answered_not_resumed(interrupt)
        except Exception:  # noqa: BLE001
            result.failed_interrupt_ids.append(interrupt_id)
            continue
        if outcome is None:
            continue
        reason = getattr(outcome, "run_terminal_reason", None)
        run_id = _field(interrupt, "run_id")
        if reason is not None and run_id:
            result.runs_to_cancel.append((run_id, reason))
    return result


def sweep_executing_actions(
    candidates: list[dict[str, Any]], *, actions: ExecutingActionSweepPort
) -> ExecutingActionSweepResult:
    """End executing actions stuck 15 minutes past their run's end.

    Each candidate pairs the action record with its ``run_ended_at`` (the sweep
    needs the run's end time to measure the grace). ``sweep_executing_after_run_
    end`` is a no-op for an action no longer executing or still inside the grace,
    so the worker calls it for every candidate and lets the domain rule decide.
    One failing candidate is recorded and the sweep continues.
    """
    result = ExecutingActionSweepResult()
    for candidate in candidates:
        action = candidate.get("action")
        run_ended_at = candidate.get("run_ended_at", "")
        action_id = _field(action, "action_id")
        try:
            swept = actions.sweep_executing_after_run_end(action, run_ended_at=run_ended_at)
        except Exception:  # noqa: BLE001
            result.failed_action_ids.append(action_id)
            continue
        if swept:
            result.swept_action_ids.append(action_id)
    return result


def _field(obj: Any, name: str) -> str:
    """Read ``name`` from a dict or an object, as a string ('' when absent)."""
    if obj is None:
        return ""
    if isinstance(obj, dict):
        return str(obj.get(name, ""))
    return str(getattr(obj, name, ""))
