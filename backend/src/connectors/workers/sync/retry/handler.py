"""Background retry of a sync's failed objects (Retry all, by reason, by prefix).

Started by the API with ``{jobId, runId, connectorId, tenantId, bucketName,
targetQueueUrl, reason?, prefix?}``. Pages through the job's failed objects,
keeps those matching the filter, claims each page (failed -> retrying, so no key is
queued twice), and sends them to the sync work queue with ``retry: true``. Progress
is added to the job's ``RUN#retry`` row. Before the invocation runs out of time it
invokes itself again with the page cursor, so one run covers any number of
objects. A run the API replaced or cancelled (another run id) stops.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra import sync_failures

from shared_utilities.sqs_send import PLATFORM_TENANT, send_message_batch

logger = Logger()

SYNC_JOB_TABLE = os.environ.get("SYNC_JOB_TABLE", "")
SYNC_WORK_QUEUE_URL = os.environ.get("SYNC_WORK_QUEUE_URL", "")

#: Leave this much of the invocation for the last page and the hand-off.
_RESERVE_MS = 60_000
_PAGE = 1000

dynamodb = boto3.resource("dynamodb")
sqs = boto3.client("sqs")
lambda_client = boto3.client("lambda")


def _queue(keys: list[str], base: dict[str, Any]) -> list[str]:
    """Send ``keys``; return those the queue refused."""
    refused: list[str] = []
    for i in range(0, len(keys), 10):
        chunk = keys[i : i + 10]
        (resp,) = send_message_batch(
            SYNC_WORK_QUEUE_URL,
            [{"body": {**base, "key": k, "retry": True}} for k in chunk],
            tenant_id=base.get("tenantId") or PLATFORM_TENANT,
            client=sqs,
        )
        refused += [chunk[int(f["Id"])] for f in resp.get("Failed") or []]
    return refused


@logger.inject_lambda_context
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    table = dynamodb.Table(SYNC_JOB_TABLE)
    job_id, run_id = event["jobId"], event["runId"]
    run = sync_failures.get_run(table, job_id)
    if not run or run.get("runId") != run_id or run.get("status") != "running":
        logger.info(
            "Sync retry run superseded; stopping", extra={"job_id": job_id, "run_id": run_id}
        )
        return {"status": "superseded"}
    base = {
        "connectorId": event.get("connectorId", ""),
        "tenantId": event.get("tenantId", ""),
        "syncJobId": job_id,
        "bucketName": event.get("bucketName", ""),
        "targetQueueUrl": event.get("targetQueueUrl", ""),
    }
    cursor = event.get("cursor")
    try:
        while True:
            keys, cursor = sync_failures.page_failed(
                table,
                job_id,
                reason=event.get("reason"),
                prefix=event.get("prefix"),
                start=cursor,
                limit=_PAGE,
            )
            claimed = sync_failures.claim_keys(table, job_id, keys) if keys else []
            refused = _queue(claimed, base) if claimed else []
            for key in refused:
                sync_failures.record_retry_failure(
                    table, job_id, key, "could not be queued for retry"
                )
            sync_failures.add_run_progress(
                table, job_id, run_id, queued=len(claimed) - len(refused), scanned=len(keys)
            )
            logger.info(
                "Sync retry page",
                extra={
                    "job_id": job_id,
                    "queued": len(claimed) - len(refused),
                    "matched": len(keys),
                },
            )
            if not cursor:
                sync_failures.finish_run(table, job_id, run_id, status="completed")
                return {"status": "completed"}
            if context.get_remaining_time_in_millis() < _RESERVE_MS:
                lambda_client.invoke(
                    FunctionName=context.invoked_function_arn,
                    InvocationType="Event",
                    Payload=json.dumps({**event, "cursor": cursor}),
                )
                return {"status": "continued"}
    except Exception as exc:
        logger.exception("Sync retry run failed", extra={"job_id": job_id})
        sync_failures.finish_run(table, job_id, run_id, status="failed", error=str(exc))
        raise
