"""Single flight: at most one execution per state group (spec pipeline-state-live-entities).

The trigger worker keeps one ``SF#{gk}`` row per group in the pipeline's trigger
partition naming the execution that holds the group. Its purpose is cost and
freshness, not correctness: the store's revisions keep concurrent runs correct
anyway. This module is the pure decision; the worker reads the row, asks
``DescribeExecution`` and applies it.

Decision table (T-A11):

=========  =============================  ==============  ===========================
``SF#``    ``DescribeExecution``          age             decision
=========  =============================  ==============  ===========================
absent     —                              —               free
present    ``RUNNING``/``PENDING_REDRIVE``  any           held
present    ``SUCCEEDED``/``FAILED``/       any            free
           ``TIMED_OUT``/``ABORTED``
present    ``ExecutionDoesNotExist``      < grace         held (the start race)
present    ``ExecutionDoesNotExist``      ≥ grace         free (a failed start)
=========  =============================  ==============  ===========================

A row naming the caller's own execution is free: that is a redelivery of the start
that wrote it (``StartExecution`` is idempotent on the name), and holding it would
make the start wait out its own grace period.

Pure and stdlib-only: the trigger worker ships it in its own small zip.
"""

from __future__ import annotations

import random
from enum import StrEnum

#: Statuses of an execution that still holds its group.
HOLDING_STATUSES = frozenset({"RUNNING", "PENDING_REDRIVE"})
#: Statuses of an execution that has released its group.
TERMINAL_STATUSES = frozenset({"SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"})


class Decision(StrEnum):
    FREE = "free"
    HELD = "held"


def decide(
    *,
    row_execution: str,
    own_execution: str,
    status: str | None,
    age_seconds: float,
    grace_seconds: float,
) -> Decision:
    """Whether a start may claim the group.

    ``row_execution`` is the execution the ``SF#`` row names (``""`` = no row);
    ``status`` is its ``DescribeExecution`` status, ``None`` when Step Functions
    answered ``ExecutionDoesNotExist``; ``age_seconds`` is ``now - started_at``.
    """
    if not row_execution or row_execution == own_execution:
        return Decision.FREE
    if status is None:
        return Decision.HELD if age_seconds < grace_seconds else Decision.FREE
    if status in TERMINAL_STATUSES:
        return Decision.FREE
    # RUNNING, PENDING_REDRIVE, and any status Step Functions adds later: a
    # status this code does not know must not let a second run start.
    return Decision.HELD


def hold_delay_seconds(delay: int, rng: random.Random | None = None) -> int:
    """The re-poll delay of a held start: flat, with a third of it jittered.

    Flat rather than the throttle path's exponential schedule, because the wait is
    for one run to end, not for a ceiling to drain; the default 6 s gives 4-6 s.
    """
    r = rng or random
    base = max(3, int(delay))
    return max(1, min(900, int(base * 2 / 3 + r.uniform(0, base / 3))))


def is_expired(*, now: float, deadline: float) -> bool:
    """Whether a held start has waited past its hold budget."""
    return now >= deadline


# ---------------------------------------------------------------------------
# Streaming pipelines: one waiter per group (settings.state.coalesce)
# ---------------------------------------------------------------------------


class WaiterAction(StrEnum):
    """What a start of a streaming pipeline does about the group's waiter."""

    #: Claim the group (free) and run.
    CLAIM = "claim"
    #: Record this start as the group's waiter and re-queue it (held).
    WAIT = "wait"
    #: A newer (or sticky) start is the waiter: acknowledge this one, start nothing.
    SUPERSEDED = "superseded"


def waiter_decision(
    *,
    free: bool,
    own_execution: str,
    coalescible: bool,
    was_held: bool,
    waiter_execution: str,
    waiter_sticky: bool,
) -> WaiterAction:
    """The waiter rule for a start of a pipeline that declares ``coalesce``.

    ``coalescible`` — the start's source event ``detail-type`` is listed in
    ``coalesce.eventTypes``; any other start (an hour-complete event, a spawned
    run) is *sticky*. ``was_held`` — the start was re-queued by a hold before.
    ``waiter_execution`` / ``waiter_sticky`` — the ``SF#`` row's waiter (``""``
    = none).

    * Free group: a re-queued start that is no longer the waiter was replaced
      while it waited, so it is superseded; otherwise it claims.
    * Held group: the same replaced-waiter rule; a coalescible start never
      displaces a sticky waiter (the sticky run reads the stream to its head
      anyway); otherwise this start becomes the waiter (newer replaces older).
    """
    replaced = was_held and bool(waiter_execution) and waiter_execution != own_execution
    if replaced:
        return WaiterAction.SUPERSEDED
    if free:
        return WaiterAction.CLAIM
    if waiter_sticky and coalescible and waiter_execution != own_execution:
        return WaiterAction.SUPERSEDED
    return WaiterAction.WAIT


def waiter_after_claim(
    *, own_execution: str, waiter_execution: str, waiter_sticky: bool
) -> tuple[str, bool]:
    """The ``(waiter, sticky)`` the row carries once ``own_execution`` claims the group.

    * No waiter, or the claimer was the waiter: none.
    * A sticky waiter that is not the claimer: it stays (it has work the
      claimer's start did not carry).
    * A coalescible waiter that is not the claimer: the claimer's run reads the
      stream to its head, which is all that waiter would have done, so the
      claimer takes the slot (non-sticky). The old waiter's next poll then sees a
      waiter that is not itself and is superseded instead of queueing behind the
      run that already covers it.
    """
    if not waiter_execution or waiter_execution == own_execution:
        return "", False
    if waiter_sticky:
        return waiter_execution, True
    return own_execution, False


def deadline_after(
    *,
    previous_holder: str,
    holder: str,
    deadline: float,
    now: float,
    budget: float,
) -> float:
    """A held start's deadline after a poll that saw ``holder`` hold the group.

    The budget bounds the wait for ONE run to end. When the holder changed since
    the last poll (including to ``(contended)``), the previous holder ended and the
    wait starts again, so a start behind a queue of short runs is not given up.
    """
    if previous_holder and holder and holder != previous_holder:
        return now + budget
    return deadline
