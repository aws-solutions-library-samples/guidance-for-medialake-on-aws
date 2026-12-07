"""Step-failure dead-letter records + class-based disposition (pure domain).

When a step's retries exhaust (or a non-retryable class fails once), the run
ends FAILED. This module turns each failed step into a structured dead-letter
record and decides its **disposition** from the error class — the same taxonomy
that drove the retry backoff also drives what happens after retries run out:

* capacity-class failures (``throttled`` / ``transient``) are **auto-redrive
  candidates** — a scheduled worker may re-run them after a cooldown;
* ``timeout`` and unrecognized failures need **human review** (a blind redrive
  usually just re-times-out / re-fails);
* deterministic classes (``permanent`` / ``contract`` / ``credential``) are
  **human review only** — a redrive is guaranteed to fail identically;
* a deliberate stop (a ``fail-execution`` step, ``Error: PipelineStopped``) is
  **not dead-lettered at all**: the pipeline did what its author designed, so
  there is nothing to review or redrive (:func:`is_intentional_stop`).

Pure module — no AWS imports, no I/O. The infra sender
(``infra.step_dlq.StepDlqPublisher``) serialises these to the per-tenant SQS
dead-letter queue; the ``execution_event_processor`` calls it at terminal time.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from domain.error_classes import classify_error_type
from domain.native_controls import INTENTIONAL_STOP_ERROR

__all__ = [
    "Disposition",
    "StepFailureRecord",
    "disposition_for_class",
    "build_step_failure_record",
    "AutoRedriveDecision",
    "decide_auto_redrive",
    "auto_redrive_cooldown_seconds",
    "is_intentional_stop",
    "is_synthetic_failure_row",
    "MAX_AUTO_REDRIVES",
    "AUTO_REDRIVE_COOLDOWN_SECONDS",
    "MAX_AUTO_REDRIVE_COOLDOWN_SECONDS",
    "SFN_REDRIVE_WINDOW_SECONDS",
]


class Disposition(StrEnum):
    """What the DLQ consumer should do with a dead-lettered step."""

    #: Capacity/infra failure — safe to re-run automatically after a cooldown.
    AUTO_REDRIVE = "auto_redrive"
    #: Needs a human: a fix (input/manifest/secret) or a provisioning change.
    HUMAN_REVIEW = "human_review"


#: Error class → disposition. Mirrors the retryability split in
#: contracts/errors/error-classes.json: the two capacity classes auto-redrive;
#: everything terminal or under-provisioned goes to human review.
_DISPOSITION_BY_CLASS: dict[str, Disposition] = {
    "throttled": Disposition.AUTO_REDRIVE,
    "transient": Disposition.AUTO_REDRIVE,
    "timeout": Disposition.HUMAN_REVIEW,
    "permanent": Disposition.HUMAN_REVIEW,
    "contract": Disposition.HUMAN_REVIEW,
    "credential": Disposition.HUMAN_REVIEW,
    # Never dead-lettered (``is_intentional_stop``); listed so the table is total.
    "stopped": Disposition.HUMAN_REVIEW,
}


def is_intentional_stop(error_type: str | None) -> bool:
    """True for the error a ``fail-execution`` step ends the run with."""
    return error_type == INTENTIONAL_STOP_ERROR


def is_synthetic_failure_row(
    step_name: str, failed_steps: Iterable[tuple[str, str | None]]
) -> bool:
    """True for a compiler-emitted state that only re-states another step's failure.

    The ASL compiler ends a node's failure path in a ``Fail`` state it names
    after the node: ``Handle_{instance_id}_Error`` for the per-node handler,
    ``{state}__failed`` for a routed failure output, ``{state}__timed_out`` for
    a timeout route. The terminal history fill writes a ``failed`` step row for
    those states too, so dead-lettering every failed row produced TWO records
    per failure (and a second redrive attempt that could only fail): one for the
    node that failed and one for the handler that merely reported it.

    ``failed_steps`` are ``(step_name, node_instance_id)`` pairs of the run's
    failed rows. A handler is synthetic only when the step it reports on is
    among them — by instance id for ``Handle_…`` (the compiler names handlers
    by instance id, states by alias), by state name for the suffix forms. A
    handler whose owner did not fail is kept: nothing else records that failure.
    Authored aliases are ``^[a-z0-9_]{1,32}$`` and compiler-uniqued, so they
    never start with ``Handle_`` nor end in ``__failed`` / ``__timed_out``.
    """
    names: set[str] = set()
    instance_ids: set[str] = set()
    for name, instance_id in failed_steps:
        if name:
            names.add(name)
        if instance_id:
            instance_ids.add(instance_id)
    if step_name.startswith("Handle_") and step_name.endswith("_Error"):
        owner = step_name[len("Handle_") : -len("_Error")]
        return bool(owner) and (owner in instance_ids or owner in names)
    for suffix in ("__failed", "__timed_out"):
        if step_name.endswith(suffix):
            return step_name[: -len(suffix)] in names
    return False


def disposition_for_class(error_class: str | None) -> Disposition:
    """Disposition for a taxonomy class. Unrecognized → human review (fail safe).

    Human review is the conservative default: never auto-redrive something whose
    failure mode we do not understand.
    """
    if not error_class:
        return Disposition.HUMAN_REVIEW
    return _DISPOSITION_BY_CLASS.get(error_class, Disposition.HUMAN_REVIEW)


@dataclass(frozen=True)
class StepFailureRecord:
    """A dead-letter record for one failed step of one execution.

    Carries enough to (a) auto-redrive the right execution/step, (b) triage by
    class in a human-review view, and (c) open the middleware's ``error.json``
    without a prior lookup.
    """

    tenant_id: str
    pipeline_id: str
    execution_id: str
    step_name: str
    node_type: str
    node_version: str
    error_type: str  # raw errorType (e.g. NodeContractError / States.Timeout)
    error_class: str  # taxonomy class (throttled|...|unrecognized)
    error_message: str
    disposition: Disposition
    attempt: int = 0
    node_run_id: str = ""
    error_json_uri: str = ""
    failed_at: str = ""
    #: Additive, class-specific hints (e.g. retryAfterSeconds). Reserved.
    detail: dict[str, Any] = field(default_factory=dict)

    def to_message(self) -> dict[str, Any]:
        """The SQS message body (JSON-serialisable)."""
        return {
            "tenant_id": self.tenant_id,
            "pipeline_id": self.pipeline_id,
            "execution_id": self.execution_id,
            "step_name": self.step_name,
            "node_type": self.node_type,
            "node_version": self.node_version,
            "error_type": self.error_type,
            "error_class": self.error_class,
            "error_message": self.error_message,
            "disposition": self.disposition.value,
            "attempt": self.attempt,
            "node_run_id": self.node_run_id,
            "error_json_uri": self.error_json_uri,
            "failed_at": self.failed_at,
            "detail": self.detail,
        }

    def message_group_id(self) -> str:
        """FIFO group key: one ordered lane per (execution, step).

        Retries/redrives of the same step stay ordered; distinct steps and
        executions are processed in parallel.
        """
        return f"{self.execution_id}:{self.step_name}"


def build_step_failure_record(
    *,
    tenant_id: str,
    pipeline_id: str,
    execution_id: str,
    step_name: str,
    error_type: str | None,
    error_message: str | None,
    node_type: str = "",
    node_version: str = "",
    attempt: int = 0,
    node_run_id: str = "",
    error_json_uri: str = "",
    failed_at: str = "",
) -> StepFailureRecord:
    """Build a :class:`StepFailureRecord`, classifying + routing by error class."""
    error_class, _classified = classify_error_type(error_type or None)
    resolved_class = error_class or "unrecognized"
    return StepFailureRecord(
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        execution_id=execution_id,
        step_name=step_name,
        node_type=node_type,
        node_version=node_version,
        error_type=error_type or "",
        error_class=resolved_class,
        error_message=error_message or "",
        disposition=disposition_for_class(error_class),
        attempt=attempt,
        node_run_id=node_run_id,
        error_json_uri=error_json_uri,
        failed_at=failed_at,
    )


# ---------------------------------------------------------------------------
# Auto-redrive decision (consumer side)
# ---------------------------------------------------------------------------

#: Cap on how many times one execution is redriven in total. The worker compares
#: it with the execution's OWN redrive count (SFN ``DescribeExecution``
#: ``redriveCount``), never with the SQS receive count: every redrive that fails
#: again dead-letters brand-new messages whose receive count starts at 1, so a
#: receive-count cap never trips (seen on a test deployment: one execution redriven 2,447
#: times). After this many the message is routed to human review instead.
MAX_AUTO_REDRIVES = 3

#: Base cooldown before an auto-redrive fires. Long enough that a downstream
#: throttle window has plausibly cleared before we re-run (the throttled contract
#: class backs off to a 300s ceiling on the retry side; this is the post-terminal
#: wait). It doubles per prior redrive (:func:`auto_redrive_cooldown_seconds`).
AUTO_REDRIVE_COOLDOWN_SECONDS = 120

#: Ceiling on the exponential cooldown, so a long backoff stays well inside the
#: 14-day redrive window and the 14-day SQS retention.
MAX_AUTO_REDRIVE_COOLDOWN_SECONDS = 3600

#: Native SFN RedriveExecution is only possible within 14 days of the run.
SFN_REDRIVE_WINDOW_SECONDS = 14 * 24 * 60 * 60


class AutoRedriveDecision(StrEnum):
    """What the redrive worker should do with a dead-lettered message."""

    #: Re-drive the execution now (native SFN RedriveExecution).
    REDRIVE = "redrive"
    #: Not yet — the cooldown has not elapsed; requeue with a delay.
    WAIT = "wait"
    #: Do not auto-redrive — hand to human review (wrong class, attempts
    #: exhausted, or outside the SFN redrive window).
    HUMAN_REVIEW = "human_review"


def auto_redrive_cooldown_seconds(
    redrive_count: int,
    *,
    base_seconds: int = AUTO_REDRIVE_COOLDOWN_SECONDS,
    max_seconds: int = MAX_AUTO_REDRIVE_COOLDOWN_SECONDS,
) -> int:
    """Exponential cooldown before the next redrive: ``base * 2**redrive_count``.

    120 s before the first redrive, then 240 s, 480 s, … capped at
    ``max_seconds``. A negative count is treated as 0.
    """
    count = max(0, int(redrive_count))
    # Bound the exponent so a huge count cannot build a huge int before the cap.
    return min(max_seconds, base_seconds * (2 ** min(count, 32)))


def decide_auto_redrive(
    *,
    disposition: Disposition,
    redrive_count: int,
    seconds_since_failure: float,
    execution_age_seconds: float,
    cooldown_seconds: int | None = None,
    max_auto_redrives: int = MAX_AUTO_REDRIVES,
) -> AutoRedriveDecision:
    """Decide the fate of an ``auto_redrive`` dead-letter message.

    Pure — the worker supplies the counts/ages and executes the transition.
    ``redrive_count`` is the execution's own total redrive count (SFN
    ``redriveCount``), and ``seconds_since_failure`` is measured from the
    execution's LATEST failure (its ``stopDate``), so a redrive that fails
    again within milliseconds restarts the cooldown instead of being redriven
    at once.

    Rules:
    * Only ``AUTO_REDRIVE`` messages are ever auto-redriven; anything else →
      human review (never auto-redrive a deterministic failure).
    * At or past ``max_auto_redrives`` redrives → human review (a persistent
      capacity failure is now an operator problem, not a retry).
    * Outside the 14-day SFN redrive window → human review (native redrive is
      no longer possible; a re-run would be a different, potentially
      output-duplicating action a human should choose).
    * Within the cooldown → WAIT (requeue with delay). The cooldown defaults to
      :func:`auto_redrive_cooldown_seconds` of ``redrive_count``.
    * Otherwise → REDRIVE.
    """
    if disposition != Disposition.AUTO_REDRIVE:
        return AutoRedriveDecision.HUMAN_REVIEW
    if redrive_count >= max_auto_redrives:
        return AutoRedriveDecision.HUMAN_REVIEW
    if execution_age_seconds > SFN_REDRIVE_WINDOW_SECONDS:
        return AutoRedriveDecision.HUMAN_REVIEW
    cooldown = (
        auto_redrive_cooldown_seconds(redrive_count)
        if cooldown_seconds is None
        else cooldown_seconds
    )
    if seconds_since_failure < cooldown:
        return AutoRedriveDecision.WAIT
    return AutoRedriveDecision.REDRIVE
