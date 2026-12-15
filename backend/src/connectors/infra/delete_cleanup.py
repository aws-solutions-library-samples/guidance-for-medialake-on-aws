"""Ask a type's worker to prepare for the connector's deletion.

A type that declares the ``cleanup`` capability answers a bounded ``{"action": "cleanup"}``
before the platform marks its connector deleted and tears its infrastructure down. The worker
stops its work, aborts the uploads it has open and removes its own state rows; each call
takes at most :data:`CALL_BUDGET_SECONDS` and resumes where the last one stopped, so a
connector holding 100,000 rows takes several calls, across as many ``DELETE`` requests as
needed. Nothing here knows any connector type.

The worker answers ``{"done": bool, "phase": str, ...}``. A refusal or failure reaches the
caller as :class:`~infra.worker_dispatch.WorkerCallFailed` and the delete does not start:
the connector is unchanged except that its worker has stopped, and the delete can be sent
again.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from infra.worker_dispatch import invoke_worker

__all__ = ["CALL_BUDGET_SECONDS", "CLEANUP_ACTION", "CleanupProgress", "has_worker", "run"]

CLEANUP_ACTION = "cleanup"
#: What one worker call may take. Under the 27 s a synchronous worker call is given.
CALL_BUDGET_SECONDS = 20
#: What one request spends in all, under API Gateway's 29 s.
REQUEST_BUDGET_SECONDS = 22
#: A further call is made only if at least this much of the request is left.
_MIN_CALL_SECONDS = 6


@dataclass(frozen=True)
class CleanupProgress:
    done: bool
    phase: str


def has_worker(item: Mapping[str, Any]) -> bool:
    """Whether the connector has a worker to ask (one that never got built has no state)."""
    return bool(item.get("lambda_function_name") or item.get("lambda_function_arn"))


def run(
    item: Mapping[str, Any],
    *,
    invoke: Callable[..., Any] = invoke_worker,
    clock: Callable[[], float] = time.monotonic,
) -> CleanupProgress:
    """Call the worker's ``cleanup`` until it answers ``done`` or this request's time is
    spent. Raises :class:`~infra.worker_dispatch.WorkerCallFailed` when the worker fails."""
    deadline = clock() + REQUEST_BUDGET_SECONDS
    while True:
        budget = min(CALL_BUDGET_SECONDS, deadline - clock() - 2)
        answer = invoke(item, CLEANUP_ACTION, {"budgetSeconds": budget})
        answer = answer if isinstance(answer, Mapping) else {}
        progress = CleanupProgress(
            done=answer.get("done") is True, phase=str(answer.get("phase") or "")
        )
        if progress.done or deadline - clock() < _MIN_CALL_SECONDS:
            return progress
