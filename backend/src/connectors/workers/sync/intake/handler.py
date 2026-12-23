"""Sync intake Lambda: S3 Batch's target in generated-manifest mode.

The sync engine creates one of these for each sync, with reserved concurrency, and
deletes it when the sync succeeds. S3 Batch calls it once per object. It only puts
the object on the sync work queue, so it runs in milliseconds; the reservation
means a busy account never throttles Batch (a throttled Batch backs off about 6
minutes at a time). The shared consumer reads the queue at its own configured pace.

Deliberately dependency-free (boto3 and the standard library only): it is created
from one small code package with no layers attached.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import unquote_plus

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

SYNC_WORK_QUEUE_URL = os.environ.get("SYNC_WORK_QUEUE_URL", "")
SYNC_JOB_TABLE = os.environ.get("SYNC_JOB_TABLE", "")

sqs = boto3.client("sqs")
dynamodb = boto3.client("dynamodb")


def _task_bucket(task: dict[str, Any]) -> str:
    """Schema 2.0 names the bucket as ``s3Bucket``; 1.0 sent ``s3BucketArn``."""
    return task.get("s3Bucket") or (task.get("s3BucketArn") or "").rsplit(":", 1)[-1]


def _count_skipped(job_id: str, n: int) -> None:
    """Count folder placeholders as processed, so the sync can reach its total."""
    if not SYNC_JOB_TABLE or not job_id or not n:
        return
    try:
        dynamodb.update_item(
            TableName=SYNC_JOB_TABLE,
            Key={"PK": {"S": f"JOB#{job_id}"}, "SK": {"S": "INFO"}},
            UpdateExpression=(
                "SET stats.objects_skipped = if_not_exists(stats.objects_skipped, :z) + :n, "
                "stats.total_objects_processed = "
                "if_not_exists(stats.total_objects_processed, :z) + :n"
            ),
            ExpressionAttributeValues={":n": {"N": str(n)}, ":z": {"N": "0"}},
        )
    except Exception as exc:  # noqa: BLE001 — counting must not fail the task
        logger.warning(
            json.dumps({"message": "Failed to count skipped objects", "error": str(exc)})
        )


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    """Queue each task's object; return one S3 Batch result per task."""
    args = (event.get("job") or {}).get("userArguments") or {}
    job_id = args.get("syncJobId", "")
    bucket_name = args.get("bucketName", "")
    import_history = str(args.get("importHistory", "")).lower() == "true"
    max_versions = int(args.get("maxVersions") or 0)
    # The connector's include/exclude filter, passed on as the engine wrote it; the
    # processor applies it (this function carries no platform code).
    prefix_filter = args.get("prefixFilter") or ""
    results: list[dict[str, str]] = []
    skipped = 0
    for task in event.get("tasks") or []:
        task_id = task.get("taskId", "")
        bucket = _task_bucket(task)
        if bucket != bucket_name:
            results.append(
                {
                    "taskId": task_id,
                    "resultCode": "PermanentFailure",
                    "resultString": f"object is not in the connector's bucket {bucket_name!r}",
                }
            )
            continue
        key = unquote_plus(task.get("s3Key", ""))
        if not key or key.endswith("/"):
            skipped += 1
            results.append(
                {"taskId": task_id, "resultCode": "Succeeded", "resultString": "skipped"}
            )
            continue
        # A versioned bucket's generated manifest names the CURRENT version ("null"
        # in an unversioned bucket); the consumer compares it with the catalog's.
        version_id = task.get("s3VersionId")
        try:
            # The engine deploys this Lambda from this directory alone, with no layers, so
            # shared_utilities.sqs_send is not importable here. The body carries tenantId.
            sqs.send_message(  # noqa: managed-queue
                QueueUrl=SYNC_WORK_QUEUE_URL,
                MessageBody=json.dumps(
                    {
                        "connectorId": args.get("connectorId", ""),
                        "tenantId": args.get("tenantId", ""),
                        "syncJobId": job_id,
                        "bucketName": bucket_name,
                        "targetQueueUrl": args.get("targetQueueUrl", ""),
                        "key": key,
                        **(
                            {"versionId": version_id} if version_id and version_id != "null" else {}
                        ),
                        "importHistory": import_history,
                        "maxVersions": max_versions,
                        **({"prefixFilter": prefix_filter} if prefix_filter else {}),
                    }
                ),
            )
        except Exception as exc:  # noqa: BLE001 — nothing ran yet; S3 Batch may retry
            logger.warning(
                json.dumps({"message": "Sync enqueue failed", "key": key, "error": str(exc)})
            )
            results.append(
                {
                    "taskId": task_id,
                    "resultCode": "TemporaryFailure",
                    "resultString": f"enqueue failed: {exc}"[:1000],
                }
            )
            continue
        results.append({"taskId": task_id, "resultCode": "Succeeded", "resultString": "queued"})
    _count_skipped(job_id, skipped)
    codes = [
        r["resultString"] if r["resultCode"] == "Succeeded" else r["resultCode"] for r in results
    ]
    # One line per invocation, carrying the job id: the sync live view filters on it.
    logger.info(
        json.dumps(
            {
                "message": "Sync intake batch",
                "job_id": job_id,
                "queued": codes.count("queued"),
                "skipped": codes.count("skipped"),
                "retry": codes.count("TemporaryFailure"),
                "refused": codes.count("PermanentFailure"),
            }
        )
    )
    return {
        "invocationSchemaVersion": event.get("invocationSchemaVersion", "1.0"),
        "treatMissingKeysAs": "PermanentFailure",
        "invocationId": event.get("invocationId", ""),
        "results": results,
    }
