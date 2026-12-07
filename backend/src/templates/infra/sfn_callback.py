"""The **only** module permitted to complete or fail a waiting import task.

A callback token is a bearer credential: whoever holds it can advance somebody else's
import. It is therefore held on the same custody terms as a secret — persisted only on
the job item, stripped from every API response, null in every emitted event, and
consumable from exactly one module. That last clause is the reason this file exists at
all: ``SendTaskSuccess`` is two lines of boto3, and if two modules could call it, "who
can resume a parked job" would have two answers and the narrower one would not be the
enforced one.

Two further rules that are easy to lose:

* **A dead token is a client error, not a server error.** A park whose execution has
  already timed out or been stopped raises ``TEMPLATE-026`` — the user gets "this park
  expired, submit a fresh import" rather than a 500 that reads as our fault.
* **The token is never logged.** Not at debug, not in an exception message. The failure
  paths log the *job id*, which is the thing an operator can actually act on.

"""

from __future__ import annotations

import json
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.errors import ParkExpiredError

logger = Logger(child=True)

_sfn: Any = None

__all__ = ["fail_waiting_task", "resume_waiting_task"]

#: Step Functions' own vocabulary for "that token is no longer waiting". All three mean
#: the same thing to a user — the park is over — so they collapse to one refusal rather
#: than three the client would have to learn.
_DEAD_TOKEN_ERRORS = frozenset(
    {"TaskDoesNotExist", "TaskTimedOut", "InvalidToken", "ExecutionDoesNotExist"}
)


def _client() -> Any:
    global _sfn  # noqa: PLW0603 — lazy singleton, same pattern as orchestrator
    if _sfn is None:
        _sfn = boto3.client("stepfunctions")
    return _sfn


def resume_waiting_task(
    *, task_token: str, job_id: str, payload: dict[str, Any] | None = None
) -> None:
    """Let the parked execution carry on. **The only caller is the bindings route.**

    Raises:
        ParkExpiredError: (``TEMPLATE-026``) the park is over — the execution timed out,
            was stopped, or already resumed. The job is not advanced by this call, so
            the caller must not have transitioned it first without being prepared to
            answer for that.
    """
    if not task_token:
        raise ParkExpiredError(
            f"import job {job_id} is not holding a resume credential; its park has ended"
        )
    try:
        _client().send_task_success(
            taskToken=task_token,
            # The waiting state discards this (``result_path`` is DISCARD) — the job
            # item is the authority for what was supplied, not the execution's state.
            # Sent as an object anyway because the API requires valid JSON.
            output=json.dumps(payload or {"resumed": True}),
        )
    except ClientError as exc:
        _reraise(exc, job_id)


def fail_waiting_task(*, task_token: str, job_id: str, reason: str) -> None:
    """End a park without resuming it — cancel's path.

    Deliberately tolerant of a dead token: cancel has *already* written the terminal
    transition by the time it gets here (the callback ordering), and refusing the cancel
    because the execution had also expired would leave a terminal job reporting a
    failure the user cannot act on.
    """
    if not task_token:
        return
    try:
        _client().send_task_failure(
            taskToken=task_token, error="ImportParkEnded", cause=str(reason)[:256]
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in _DEAD_TOKEN_ERRORS:
            logger.info("Park already ended; nothing to fail", extra={"job_id": job_id})
            return
        raise


def _reraise(exc: ClientError, job_id: str) -> None:
    code = exc.response.get("Error", {}).get("Code", "")
    if code in _DEAD_TOKEN_ERRORS:
        logger.warning(
            "Resume refused: the park is no longer waiting",
            extra={"job_id": job_id, "sfn_error": code},
        )
        raise ParkExpiredError(
            f"the park on import job {job_id} has ended; submit a new import"
        ) from exc
    raise exc
