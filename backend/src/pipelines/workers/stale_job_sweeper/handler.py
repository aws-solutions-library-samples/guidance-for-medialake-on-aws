"""Stale Job Sweeper — scheduled Lambda handler.

Runs every 15 minutes to:
1. Query GSI1 for ALL pending jobs (GSI1PK="STATUS#pending")
2. For stale jobs (timeout_at <= now): fail them via SendTaskFailure
3. For active jobs (timeout_at > now): send heartbeat via SendTaskHeartbeat

This depends on GSI1 projecting ``ProjectionType.ALL``
(``async_job_infra._create_pending_jobs_table``). It was once ``KEYS_ONLY``,
which returns only ``PK``/``SK``/``GSI1PK``/``GSI1SK``, so reading
``task_token`` off a query result raised ``KeyError`` for every job — swallowed
by the per-job ``errors`` counter. The sweeper sent zero heartbeats and failed
zero stale jobs while reporting success, and long waits died at
``HeartbeatSeconds`` with ``States.HeartbeatTimeout`` despite being healthy.

A GSI read is always eventually consistent, so a record the completion router
just resumed can still appear here. That is handled rather than prevented: the
stale path only fails a job through a conditional write that requires
``status = pending`` (strongly consistent), and the heartbeat path treats a dead
task token as an abandoned record instead of an error.

"""

from __future__ import annotations

import os
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# --- AWS clients (initialized at module level for connection reuse) ---
_dynamodb = boto3.resource("dynamodb")
_sfn_client = boto3.client("stepfunctions")

# --- Environment variables ---
_PENDING_JOBS_TABLE = os.environ.get("PENDING_JOBS_TABLE", "")

# --- Constants ---
_BATCH_SIZE = 100  # Max items per GSI1 query page


@tracer.capture_method
def _query_all_pending_jobs() -> list[dict]:
    """Query GSI1 for all pending jobs.

    Returns all items with GSI1PK="STATUS#pending", paginating through
    all results.

    GSI1 projects ``ProjectionType.ALL``, so each item is the full record and
    carries ``task_token`` / ``timeout_at`` / ``status``.

    Returns:
        List of pending job items from DynamoDB.
    """
    table = _dynamodb.Table(_PENDING_JOBS_TABLE)
    items: list[dict] = []

    response = table.query(
        IndexName="GSI1",
        KeyConditionExpression="GSI1PK = :pk",
        ExpressionAttributeValues={":pk": "STATUS#pending"},
        Limit=_BATCH_SIZE,
    )
    items.extend(response.get("Items", []))

    # Paginate through all results
    while "LastEvaluatedKey" in response:
        response = table.query(
            IndexName="GSI1",
            KeyConditionExpression="GSI1PK = :pk",
            ExpressionAttributeValues={":pk": "STATUS#pending"},
            ExclusiveStartKey=response["LastEvaluatedKey"],
            Limit=_BATCH_SIZE,
        )
        items.extend(response.get("Items", []))

    return items


def _is_actionable(job: dict) -> bool:
    """True when this record is the sweeper's to act on.

    Filters two cases that are normal rather than errors:

    * ``status`` is no longer ``pending`` — the completion router resumed the
      job and the index view has not caught up yet (GSI reads are eventually
      consistent).
    * no ``task_token`` — there is nothing to call SendTask* with, so the
      record is malformed and acting on it is impossible.
    """
    pk, sk = job.get("PK"), job.get("SK")

    if job.get("status") != "pending":
        logger.info(
            "Pending job is no longer pending, skipping",
            extra={"pk": pk, "sk": sk, "status": job.get("status")},
        )
        return False
    if not job.get("task_token"):
        logger.warning(
            "Pending job has no task_token, skipping",
            extra={"pk": pk, "sk": sk},
        )
        return False
    return True


@tracer.capture_method
def _conditional_update_to_timed_out(pk: str, sk: str) -> bool:
    """Conditionally update a pending job's status to timed_out.

    Uses a condition expression to prevent double-processing: only succeeds
    if the current status is "pending".

    Args:
        pk: The partition key (TENANT#{tenant_id}).
        sk: The sort key (JOB#{event_source}#{job_id}).

    Returns:
        True if the update succeeded, False if the condition failed.
    """
    table = _dynamodb.Table(_PENDING_JOBS_TABLE)
    try:
        table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET #status = :new_status REMOVE GSI1PK, GSI1SK",
            ConditionExpression="#status = :expected_status",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":new_status": "timed_out",
                ":expected_status": "pending",
            },
        )
        return True
    except _dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
        return False


@tracer.capture_method
def _delete_pending_job(pk: str, sk: str) -> None:
    """Delete a pending_jobs record from DynamoDB.

    Args:
        pk: The partition key.
        sk: The sort key.
    """
    table = _dynamodb.Table(_PENDING_JOBS_TABLE)
    table.delete_item(Key={"PK": pk, "SK": sk})


@tracer.capture_method
def _send_task_failure(task_token: str, error: str, cause: str) -> None:
    """Call SFN SendTaskFailure with error details.

    Args:
        task_token: The Step Functions task token.
        error: The error code.
        cause: A descriptive cause message.
    """
    _sfn_client.send_task_failure(
        taskToken=task_token,
        error=error,
        cause=cause[:256],  # SFN limits cause to 256 chars
    )


@tracer.capture_method
def _send_task_heartbeat(task_token: str) -> None:
    """Call SFN SendTaskHeartbeat to reset the heartbeat timer.

    Args:
        task_token: The Step Functions task token.
    """
    _sfn_client.send_task_heartbeat(taskToken=task_token)


@tracer.capture_method
def _process_stale_job(job: dict) -> str:
    """Process a single stale job (timeout_at <= now).

    Conditionally updates status to timed_out, calls SendTaskFailure,
    then deletes the record.

    Args:
        job: The pending job DynamoDB item.

    Returns:
        "failed" if successfully processed, "skipped" if condition failed,
        "error" if an exception occurred.
    """
    pk = job["PK"]
    sk = job["SK"]
    task_token = job["task_token"]
    job_id = job.get("job_id", "unknown")
    event_source = job.get("event_source", "unknown")

    # Conditional update to prevent double-processing
    updated = _conditional_update_to_timed_out(pk, sk)
    if not updated:
        logger.info(
            "Job already processed by another handler, skipping",
            extra={"pk": pk, "sk": sk},
        )
        return "skipped"

    # Call SendTaskFailure
    cause = f"Job {event_source}/{job_id} exceeded timeout_at deadline"
    _send_task_failure(task_token, error="AsyncJobTimeout", cause=cause)

    logger.info(
        "ASYNC_JOB_TIMED_OUT",
        extra={
            "event_source": event_source,
            "job_id": job_id,
            "pk": pk,
            "sk": sk,
        },
    )

    # Delete the record after successful failure signal
    _delete_pending_job(pk, sk)

    return "failed"


@tracer.capture_method
def _process_active_job(job: dict) -> str:
    """Process a single active job (timeout_at > now).

    Sends a heartbeat to reset the SFN heartbeat timer.

    Args:
        job: The pending job DynamoDB item.

    Returns:
        "heartbeat" if successfully sent, "abandoned" if the task token is
        already dead (the record was dropped).
    """
    task_token = job["task_token"]
    job_id = job.get("job_id", "unknown")
    event_source = job.get("event_source", "unknown")

    try:
        _send_task_heartbeat(task_token)
    except (
        _sfn_client.exceptions.TaskTimedOut,
        _sfn_client.exceptions.TaskDoesNotExist,
        _sfn_client.exceptions.InvalidToken,
    ):
        # The execution already timed out, finished, or was deleted, so this
        # token can never be resumed. Drop the record instead of re-raising the
        # same doomed heartbeat on every sweep (which would otherwise inflate
        # SweeperErrors until the TTL reaped it).
        logger.info(
            "ASYNC_JOB_TOKEN_DEAD",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "pk": job.get("PK"),
                "sk": job.get("SK"),
            },
        )
        _delete_pending_job(job["PK"], job["SK"])
        return "abandoned"

    logger.info(
        "ASYNC_JOB_HEARTBEAT_SENT",
        extra={
            "event_source": event_source,
            "job_id": job_id,
        },
    )

    return "heartbeat"


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Sweep stale pending jobs and send heartbeats for active ones.

    Scheduled to run every 15 minutes via EventBridge rule.

    Flow:
    1. Query GSI1 for all pending jobs (GSI1PK="STATUS#pending")
    2. For each job where timeout_at <= now: fail it
    3. For each job where timeout_at > now: send heartbeat

    Args:
        event: The scheduled event (unused).
        context: Lambda context (unused).

    Returns:
        Summary dict with counts of actions taken.
    """
    now = int(time.time())

    # Query all pending jobs
    pending_jobs = _query_all_pending_jobs()

    logger.info(
        "Sweeper started",
        extra={"total_pending_jobs": len(pending_jobs), "current_epoch": now},
    )

    results = {
        "stale_jobs_failed": 0,
        "heartbeats_sent": 0,
        "errors": 0,
        "skipped": 0,
        "abandoned": 0,
    }

    for job in pending_jobs:
        pk = job.get("PK", "")
        sk = job.get("SK", "")

        try:
            if not _is_actionable(job):
                results["skipped"] += 1
                continue

            timeout_at = job.get("timeout_at")
            if timeout_at is None:
                # No deadline recorded. Heartbeat rather than fail: the SFN
                # state's TimeoutSeconds still bounds the wait, and killing a
                # healthy job over a missing attribute is the worse error.
                logger.warning(
                    "Pending job has no timeout_at, heartbeating instead of failing",
                    extra={"pk": pk, "sk": sk},
                )

            if timeout_at is not None and timeout_at <= now:
                # Stale job — fail it
                outcome = _process_stale_job(job)
                if outcome == "failed":
                    results["stale_jobs_failed"] += 1
                elif outcome == "skipped":
                    results["skipped"] += 1
            else:
                # Active job — send heartbeat
                outcome = _process_active_job(job)
                if outcome == "heartbeat":
                    results["heartbeats_sent"] += 1
                elif outcome == "abandoned":
                    results["abandoned"] += 1
        except Exception:
            logger.exception(
                "Error processing pending job",
                extra={"pk": pk, "sk": sk},
            )
            results["errors"] += 1

    # Emit metrics
    metrics.add_metric(
        name="StaleJobsFailed", unit=MetricUnit.Count, value=results["stale_jobs_failed"]
    )
    metrics.add_metric(
        name="HeartbeatsSent", unit=MetricUnit.Count, value=results["heartbeats_sent"]
    )
    metrics.add_metric(name="SweeperErrors", unit=MetricUnit.Count, value=results["errors"])
    metrics.add_metric(name="AbandonedJobs", unit=MetricUnit.Count, value=results["abandoned"])

    logger.info(
        "Sweeper completed",
        extra=results,
    )

    return results
