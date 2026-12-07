"""Business logic for the task_callback worker.

Consumes ``AgentTaskCompleted`` events (``media-lake.agents``, published by the
outbox relay) and resumes the parked Step Functions step a pipeline
``agent-task`` node started under ``.waitForTaskToken``:

    agent-task node → runtime runs the agent → RunService ends the run and emits
    AgentTaskCompleted → outbox relay publishes it → THIS worker →
    SendTaskSuccess / SendTaskFailure.

The worker reads the event's ``tenant_id`` and ``run_id`` and makes ONE
consistent ``GetItem`` on the run row (``PK = TENANT#{tenantId}#RUN#{runId}``,
``SK = META``), taking the Step Functions token from the run's stored task
binding (the run's ``task`` and its ``taskToken``). A run with no stored token is
skipped (not a pipeline agent-task run, or already resumed). It answers each
token exactly once: ``SendTaskSuccess`` with ``{payload_uri, status,
runId, outputRef, verdict}``, or ``SendTaskFailure`` with the Fabric error code
and a safe message. A repeated event's second call is refused by Step Functions
and logged, as before.

Any OTHER SendTask* error (throttling, AccessDenied, outage) is re-raised so the
EventBridge retry / DLQ engages instead of leaving the step parked until its token
timeout.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

from shared_utilities.tenant_keys import run_keys

logger = Logger(child=True)

_sfn = None
_table = None

AGENTS_TABLE_NAME = os.environ.get("AGENTS_TABLE_NAME", "")

#: RunStatus: a terminal run that answers the step successfully.
_SUCCESS_STATUSES = {"completed"}

#: The detail-type this worker's rule matches (AgentTaskCompleted, emitted by RunService).
MATCHED_DETAIL_TYPE = "AgentTaskCompleted"

# SendTask* error codes that mean "this token is already resolved / expired".
# These are idempotent no-ops; every other error is re-raised.
_STALE_TOKEN_CODES = frozenset({"TaskTimedOut", "TaskDoesNotExist", "InvalidToken"})


def _sfn_client():
    global _sfn
    if _sfn is None:
        _sfn = boto3.client("stepfunctions")
    return _sfn


def _agents_table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(AGENTS_TABLE_NAME)
    return _table


def extract_detail(record: dict[str, Any]) -> dict[str, Any]:
    """Pull the event detail from an EventBridge or SQS-wrapped record."""
    if "detail" in record:
        return record.get("detail") or {}
    if "body" in record:  # SQS-wrapped EventBridge
        try:
            body = json.loads(record["body"])
        except (TypeError, ValueError):
            return {}
        return body.get("detail") or {}
    return {}


def matches_agent_task_completed(record: dict[str, Any]) -> bool:
    """True iff this record is an ``AgentTaskCompleted`` event.

    The rule already filters on the detail-type, but the worker checks again so a
    misrouted event is skipped rather than mis-answered (defence in depth).
    """
    detail_type = record.get("detail-type") or record.get("detailType")
    if detail_type is None and "body" in record:
        try:
            detail_type = json.loads(record["body"]).get("detail-type")
        except (TypeError, ValueError):
            detail_type = None
    return detail_type == MATCHED_DETAIL_TYPE


def _get_run_row(tenant_id: str, run_id: str) -> dict | None:
    """One consistent ``GetItem`` on the run row (base_key).

    ``PK = TENANT#{tenantId}#RUN#{runId}``, ``SK = META`` — built with the shared
    key helper so the worker needs no Query and no run index.
    """
    pk, sk = run_keys(tenant_id, run_id)
    resp = _agents_table().get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True)
    return resp.get("Item")


def _task_token(run_row: dict | None) -> str:
    """The Step Functions token from the run's task binding."""
    task = (run_row or {}).get("task") or {}
    return task.get("taskToken") or task.get("task_token") or ""


def _success_output(detail: dict[str, Any], run_id: str, output_ref: str) -> str:
    """The SendTaskSuccess output the pipeline step's ResultSelector reads.

    Carries ``payload_uri`` and ``status`` (read by the generic task-token
    ``ResultSelector`` from the root) plus the task-start ``runId``, ``outputRef`` (the same
    URI) and ``verdict``.
    """
    return json.dumps(
        {
            "payload_uri": output_ref,
            "status": "completed",
            "runId": run_id,
            "outputRef": output_ref,
            "verdict": detail.get("verdict"),
        }
    )


def answer_task(record: dict[str, Any]) -> str:
    """Answer one ``AgentTaskCompleted`` event's task token exactly once.

    Returns one of ``"answered-success"``, ``"answered-failure"``,
    ``"skipped-no-token"``, ``"skipped-not-matched"`` or ``"skipped-stale-token"``.
    """
    if not matches_agent_task_completed(record):
        return "skipped-not-matched"

    detail = extract_detail(record)
    tenant_id = detail.get("tenant_id") or ""
    run_id = detail.get("run_id") or detail.get("runId") or ""
    status = (detail.get("status") or "completed").lower()
    if not tenant_id or not run_id:
        logger.warning("AgentTaskCompleted missing tenant/run; skipping")
        return "skipped-no-token"

    run_row = _get_run_row(tenant_id, run_id)
    task_token = _task_token(run_row)
    if not task_token:
        # Not a pipeline agent-task run (or already resolved) — nothing to unblock.
        logger.info(
            "No task token on the run row — nothing to resume",
            extra={"run_id": run_id, "has_run_row": bool(run_row)},
        )
        return "skipped-no-token"

    output_ref = detail.get("output_ref") or detail.get("outputRef") or ""
    try:
        if status in _SUCCESS_STATUSES:
            _sfn_client().send_task_success(
                taskToken=task_token,
                output=_success_output(detail, run_id, output_ref),
            )
            logger.info("Resumed SFN step (success)", extra={"run_id": run_id})
            return "answered-success"
        _sfn_client().send_task_failure(
            taskToken=task_token,
            error=detail.get("error_code") or "AgentTaskFailed",
            cause=(detail.get("error_message") or f"agent task status={status}")[:256],
        )
        logger.info("Resumed SFN step (failure)", extra={"run_id": run_id, "status": status})
        return "answered-failure"
    except Exception as exc:
        code = _error_code(exc)
        if code in _STALE_TOKEN_CODES:
            # A repeated event's second call is refused by Step Functions: the
            # step is already resolved or has timed out. Idempotent no-op.
            logger.warning(
                "SendTask* skipped: task token no longer valid",
                extra={"run_id": run_id, "error_code": code},
            )
            return "skipped-stale-token"
        # Throttling, AccessDenied, an outage: fail closed so the
        # EventBridge retry and the DLQ engage.
        logger.exception(
            "SendTask* failed with a non-stale error; raising for retry",
            extra={"run_id": run_id, "error_code": code},
        )
        raise


def _error_code(exc: BaseException) -> str:
    """Best-effort botocore error code (empty for non-ClientError exceptions)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", "") or "")
    return ""


def resume_tasks(event: dict[str, Any]) -> dict[str, int]:
    """Answer every completed task in the event (EventBridge or SQS batch)."""
    records = event.get("Records") or [event]
    answered = 0
    skipped = 0
    for record in records:
        outcome = answer_task(record)
        if outcome.startswith("answered"):
            answered += 1
        else:
            skipped += 1
    return {"resumed": answered, "skipped": skipped}
