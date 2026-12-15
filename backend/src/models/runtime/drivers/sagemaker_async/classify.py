"""``DescribeEndpoint`` → normalized phase, and ``FailureReason`` classification.

* An endpoint ``Failed`` for **insufficient capacity** is ``waiting_for_capacity``:
  the reconcile job retries it after a backoff of 15 min, 30 min, 1 h, … capped at 6 h
  (:func:`capacity_backoff_seconds`). The retry deletes the failed endpoint, waits until
  ``DescribeEndpoint`` is not found, and creates it again (a ``Failed`` endpoint cannot be
  updated).
* Any other ``FailureReason`` is ``failed``.
* A ``Creating`` endpoint that has started **no instance** after the launch deadline
  (:func:`launch_state`) is a capacity stall: SageMaker keeps trying for about an hour
  before it reports ``InsufficientInstanceCapacity``, and a healthy create that is only
  slow (image pull, artifact download, container health check) has an instance by then.

``Observed.phase`` (``base.py``) has no ``waiting_for_capacity`` or ``missing`` value: a
capacity failure is phase ``failed`` whose :class:`FailureClass` (and ``reason`` prefix)
is ``waiting_for_capacity``, and a missing endpoint is phase ``absent``.

Pure: no AWS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "BACKOFF_BASE_SECONDS",
    "BACKOFF_CAP_SECONDS",
    "FailureClass",
    "DEFAULT_LAUNCH_DEADLINE_SECONDS",
    "FailureKind",
    "LAUNCH_NOTICE_AFTER_SECONDS",
    "LaunchState",
    "capacity_backoff_seconds",
    "classify_failure",
    "launch_state",
    "is_capacity_failure",
    "phase_for_status",
]

BACKOFF_BASE_SECONDS = 15 * 60
BACKOFF_CAP_SECONDS = 6 * 60 * 60

#: How long a ``Creating`` endpoint may have no instance before it counts as a capacity
#: stall. SageMaker's own capacity failure takes 57-60 min. On dev17 (49 creates,
#: 2026-12-09..11) a healthy create showed its first log stream 3.6-21.7 min after
#: CreateEndpoint, and 33.9 min once when an InstancePools create fell through to a later
#: pool; cutting earlier would cancel that fallback. 40 min keeps a margin over it.
DEFAULT_LAUNCH_DEADLINE_SECONDS = 40 * 60
#: No instance after this long: the Deployment says it is waiting for a machine.
LAUNCH_NOTICE_AFTER_SECONDS = 2 * 60

FailureKind = Literal["waiting_for_capacity", "failed"]

#: FailureReason texts SageMaker uses when it cannot get instances. Kept narrow on
#: purpose: a quota error (``ResourceLimitExceeded``) or a container health-check failure
#: is not fixed by waiting, so it must stay ``failed``.
_CAPACITY = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"insufficient\s+(?:ml\s+)?(?:instance\s+)?capacity",
        r"InsufficientInstanceCapacity",
        r"(?:do not|don't|does not) have (?:sufficient|enough) capacity",
        r"unable to provision requested ml compute capacity",
        r"capacity (?:is )?(?:currently )?(?:not available|unavailable)",
    )
)

#: ``EndpointStatus`` → ``Observed.phase``.
_PHASES: dict[str, str] = {
    "Creating": "provisioning",
    "InService": "ready",
    "Updating": "updating",
    "SystemUpdating": "updating",
    "RollingBack": "updating",
    "Deleting": "deleting",
    "Failed": "failed",
    "UpdateRollbackFailed": "failed",
    "OutOfService": "failed",
}


def phase_for_status(status: str | None) -> str:
    if status is None:
        return "absent"
    return _PHASES.get(status, "failed")


def is_capacity_failure(reason: str | None) -> bool:
    return bool(reason) and any(p.search(reason or "") for p in _CAPACITY)


def capacity_backoff_seconds(attempt: int) -> int:
    """15 min, 30 min, 1 h, 2 h, 4 h, then 6 h for every later attempt (0-based)."""
    if attempt < 0:
        raise ValueError("attempt is 0-based")
    return min(BACKOFF_BASE_SECONDS * (2 ** min(attempt, 16)), BACKOFF_CAP_SECONDS)


@dataclass(frozen=True)
class FailureClass:
    kind: FailureKind
    reason: str
    #: When to retry (``waiting_for_capacity`` only).
    retry_after_seconds: int | None


def classify_failure(reason: str | None, *, attempt: int = 0) -> FailureClass:
    text = (reason or "").strip() or "endpoint failed without a FailureReason"
    if is_capacity_failure(text):
        return FailureClass("waiting_for_capacity", text, capacity_backoff_seconds(attempt))
    return FailureClass("failed", text, None)


LaunchState = Literal["started", "launching", "waiting", "stalled"]


def launch_state(
    *, age_seconds: float, deadline_seconds: int, instance_started: bool
) -> LaunchState:
    """Where a ``Creating`` endpoint is on getting its first instance.

    ``started``: an instance exists, so the launch deadline never applies (the rest of the
    create is bounded by the provisioning deadline). ``launching``: no instance yet but
    still early. ``waiting``: no instance after :data:`LAUNCH_NOTICE_AFTER_SECONDS`.
    ``stalled``: no instance after ``deadline_seconds`` (0 turns the deadline off).
    """
    if instance_started:
        return "started"
    if deadline_seconds > 0 and age_seconds >= deadline_seconds:
        return "stalled"
    if age_seconds >= LAUNCH_NOTICE_AFTER_SECONDS:
        return "waiting"
    return "launching"
