"""Re-drive & Abort domain logic.

Pure decision logic — no AWS. Governs the two re-drive modes (Resume vs Re-run),
eligibility, definition selection, and abort. The API/provisioner adapters
execute the AWS transitions; this module decides what is allowed.

- **Resume** — continue the SAME execution from its failed step (native SFN
  RedriveExecution), eligible only within the AWS 14-day redrive window and for
  a redrive-eligible terminal status; no new execution. A redrive restarts at the
  state that failed LAST, so it is refused (:func:`resume_blocker`) when the run
  ended in a ``Fail`` state: it would fail there again at once.
- **Re-run** — start a NEW execution linked via ``re_driven_from``, replaying the
  persisted (secret-free) trigger input, with a choice of as-ran snapshot vs
  current definition.
- **Abort** — StopExecution on a running execution → aborted (then re-drivable).
"""

from __future__ import annotations

from enum import StrEnum

from .models import ExecutionStatus

# AWS Step Functions redrive window (distinct from the 90-day hot window).
SFN_REDRIVE_WINDOW_DAYS = 14

# Terminal statuses eligible for re-drive.
_REDRIVE_ELIGIBLE = {
    ExecutionStatus.SUCCEEDED,
    ExecutionStatus.FAILED,
    ExecutionStatus.TIMED_OUT,
    ExecutionStatus.ABORTED,
}

# Statuses whose failure can be RESUMED (native redrive re-runs unsuccessful states).
_RESUME_ELIGIBLE = {
    ExecutionStatus.FAILED,
    ExecutionStatus.TIMED_OUT,
    ExecutionStatus.ABORTED,
}


class RedriveMode(StrEnum):
    RESUME = "resume"
    RERUN = "rerun"


class DefinitionChoice(StrEnum):
    AS_RAN = "as_ran"
    CURRENT = "current"


def is_redrive_eligible(status: ExecutionStatus) -> bool:
    """Any terminal execution can be re-driven; running cannot."""
    return status in _REDRIVE_ELIGIBLE


def is_abort_eligible(status: ExecutionStatus) -> bool:
    """Only a running execution can be aborted."""
    return status == ExecutionStatus.RUNNING


def within_redrive_window(age_seconds: float) -> bool:
    """True when the execution is still within the SFN 14-day redrive window."""
    return age_seconds <= SFN_REDRIVE_WINDOW_DAYS * 24 * 60 * 60


def offered_modes(status: ExecutionStatus, age_seconds: float) -> list[RedriveMode]:
    """Which re-drive modes are offered for a terminal execution.

    Resume is offered for failed/timed_out/aborted WITHIN the redrive window;
    Re-run is always offered for any eligible terminal status. Outside the window
    (or for succeeded), only Re-run.
    """
    if not is_redrive_eligible(status):
        return []
    modes: list[RedriveMode] = []
    if status in _RESUME_ELIGIBLE and within_redrive_window(age_seconds):
        modes.append(RedriveMode.RESUME)
    modes.append(RedriveMode.RERUN)
    return modes


class RedriveError(Exception):
    """Raised when a re-drive/abort request is not permitted."""


def validate_redrive(
    status: ExecutionStatus,
    mode: RedriveMode,
    age_seconds: float,
) -> None:
    """Validate a re-drive request; raise RedriveError when disallowed."""
    if not is_redrive_eligible(status):
        raise RedriveError(f"{status.value} is not re-drivable (terminal only)")
    if mode == RedriveMode.RESUME:
        if status not in _RESUME_ELIGIBLE:
            raise RedriveError(f"{status.value} cannot be resumed")
        if not within_redrive_window(age_seconds):
            raise RedriveError("outside the 14-day Step Functions redrive window")


# History events that open a redrive epoch: a read newest-first stops at the first one.
_EPOCH_START_EVENTS = frozenset({"ExecutionStarted", "ExecutionRedriven"})


def resume_blocker(events_newest_first: list[dict]) -> str | None:
    """Why a Resume would fail again at once, or ``None`` when it restarts real work.

    A redrive restarts at the state that failed last. A node's own task is such a
    state, and the machine now ends a plain node's failure there. A run that ended
    in a ``Fail`` state (a wired failure output ran first, ``fail-execution`` stopped
    it, or the machine predates the fix and caught the node into a handler) would
    restart at that ``Fail`` state and fail again with the same error.

    ``events_newest_first`` are Step Functions history events, newest first. Only the
    current epoch (back to the newest ``ExecutionStarted`` / ``ExecutionRedriven``)
    counts: a ``Fail`` state of an earlier attempt is not where this run stopped.
    """
    for event in events_newest_first:
        kind = event.get("type")
        if kind in _EPOCH_START_EVENTS:
            return None
        if kind == "FailStateEntered":
            name = (event.get("stateEnteredEventDetails") or {}).get("name") or "a Fail state"
            return (
                f"The run ended in the Fail state '{name}', which a resume would restart "
                "and fail again at once. Use Re-run instead."
            )
    return None


def succeeded_rerun_warning(status: ExecutionStatus) -> str | None:
    """Caution when re-running a succeeded execution (duplicate/overwrite outputs)."""
    if status == ExecutionStatus.SUCCEEDED:
        return "Re-running a succeeded run may create duplicate or overwriting outputs."
    return None


def unresolved_rerun_referents(
    *,
    had_input_subjects: bool,
    has_trigger_input: bool,
    has_trigger_input_uri: bool,
) -> list[str]:
    """Referents a Re-run needs but can no longer resolve.

    Re-run replays the persisted (secret-free) trigger input. If the original
    run consumed input assets but neither the inline trigger input nor its S3
    reference survived (e.g. the payload aged out or the referenced input was
    deleted/moved), the Re-run cannot faithfully reproduce the original — the
    caller must surface the unresolved reference rather than silently start a
    run that will fail. Returns human-readable referent labels (empty = OK).
    """
    unresolved: list[str] = []
    if had_input_subjects and not (has_trigger_input or has_trigger_input_uri):
        unresolved.append("trigger_input")
    return unresolved
