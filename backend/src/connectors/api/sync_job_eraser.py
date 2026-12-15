"""Ends one connector's running syncs and deletes its sync-job rows.

Started by the tenant erasure worker (``tenant_erasure_worker._delete_sync_jobs``) with
``{"connectorId": ...}``. It runs on its own role, the only one in the connectors domain
that may delete from the sync-job table or delete a sync's intake function: the API role,
which the erasure worker shares, only queues work and updates job rows.

**Running syncs first.** Each sync of the connector that has not ended is marked
``cancelled`` (so the work queue consumer and the relay drop what is still queued for it),
its S3 Batch job is cancelled, and its per-sync intake Lambda is deleted. The intake
function holds a reserved concurrency of its own (300 by default); a function left behind
keeps it from every later sync in the account. A function is found by the name the job
row records and by the name derived from the job id (the engine creates the function
before it writes its name on the row). A failed sync keeps a function for a retry, so a
job that has ended is released through the name on its row too.

Then the jobs are found through the table's connector index and each ``JOB#`` partition is
deleted whole. Idempotent: a repeat finds nothing left. A resource that cannot be released
raises, so the erasure is not acknowledged and is retried. The worker calls this twice (see
``tenant_erasure_worker.teardown_tenant_connectors``): the second call, after the connector
rows are gone, releases a sync engine that was starting while the first one ran.
"""

from __future__ import annotations

import os
import time
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

__all__ = ["delete_sync_jobs", "handler", "release_job"]

#: Statuses of a sync that is still running.
_ACTIVE = ("pending", "discovering", "processing")
#: Error codes worth another try: throttling, and a function that is still being created
#: or updated (Lambda answers a delete with a conflict until it is Active or Failed).
_RETRY_CODES = frozenset(
    {"TooManyRequestsException", "ResourceConflictException", "ServiceException", "Throttling"}
)
_ATTEMPTS = 6


def intake_prefix() -> str:
    """``{resource_prefix}-{environment}-sync-intake-`` (``infra.sync_intake.function_name_prefix``).

    Empty when the deployment names are not configured (a local run): nothing is deleted.
    """
    prefix, env = os.environ.get("RESOURCE_PREFIX", ""), os.environ.get("ENVIRONMENT", "")
    return f"{prefix}-{env}-sync-intake-" if prefix and env else ""


def intake_name_for(job_id: str) -> str:
    """The name the sync engine gives a job's intake function (``infra.sync_intake.function_name``).

    shortcut: duplicated here because this function ships without the ``infra`` package;
    a test pins the two together.
    """
    return intake_prefix() + job_id.replace("-", "")[:16]


def _retrying(call: Any) -> Any:
    for attempt in range(_ATTEMPTS):
        try:
            return call()
        except ClientError as err:
            code = err.response.get("Error", {}).get("Code", "")
            if code not in _RETRY_CODES or attempt == _ATTEMPTS - 1:
                raise
            time.sleep(min(2.0**attempt, 20.0))


def _delete_function(lambda_client: Any, name: str) -> bool:
    """Delete an intake function (its reservation goes with it); False if it was gone."""
    prefix = intake_prefix()
    if not prefix or not name.startswith(prefix):
        raise ValueError(f"{name!r} is not a sync-intake function")
    try:
        _retrying(lambda: lambda_client.delete_function(FunctionName=name))
        return True
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return False
        raise


def _cancel_batch_job(s3control: Any, batch_job_id: str) -> None:
    """Cancel the sync's S3 Batch job; one already finished or gone is fine."""
    try:
        _retrying(
            lambda: s3control.update_job_status(
                AccountId=os.environ["ACCOUNT_ID"],
                JobId=batch_job_id,
                RequestedJobStatus="Cancelled",
                StatusUpdateReason="The sync's tenant was erased",
            )
        )
    except ClientError as err:
        error = err.response.get("Error", {})
        code = error.get("Code", "")
        # NoSuchJobException: gone. JobStatusException: already in a final state. S3 Control
        # also answers a finished job with InvalidRequest "Requested job status forbidden"
        # (seen live): that job is done, so there is nothing to cancel either.
        finished = (
            code == "InvalidRequest"
            and "job status forbidden" in str(error.get("Message", "")).lower()
        )
        if code not in {"NoSuchJobException", "JobStatusException"} and not finished:
            raise


def release_job(table: Any, job: dict[str, Any], *, lambda_client: Any, s3control: Any) -> int:
    """Cancel one sync and delete its intake function; return the functions deleted."""
    job_id = str(job.get("job_id") or str(job["PK"]).removeprefix("JOB#"))
    status = job.get("status")
    meta = job.get("metadata") or {}
    names: list[str] = []
    if meta.get("intake_function"):
        names.append(str(meta["intake_function"]))
    # A worker sync (the connector's own worker walks the remote system) has no intake
    # function and no S3 Batch job: only the batch engine derives one.
    if status in _ACTIVE and job.get("engine") != "worker" and intake_prefix():
        names.append(intake_name_for(job_id))
    if status in _ACTIVE:
        try:
            table.update_item(
                Key={"PK": job["PK"], "SK": "INFO"},
                UpdateExpression="SET #s = :cancelled, status_message = :msg",
                ConditionExpression="#s IN (:p, :d, :r)",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":cancelled": "cancelled",
                    ":msg": "Cancelled: the tenant was erased",
                    ":p": "pending",
                    ":d": "discovering",
                    ":r": "processing",
                },
            )
        except ClientError as err:
            if err.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
        if meta.get("batch_job_id") and os.environ.get("ACCOUNT_ID"):
            _cancel_batch_job(s3control, str(meta["batch_job_id"]))
    deleted = 0
    for name in dict.fromkeys(names):
        if intake_prefix() and _delete_function(lambda_client, name):
            deleted += 1
    return deleted


def delete_sync_jobs(connector_id: str) -> dict[str, int]:
    """End every sync of one connector and delete its rows.

    Returns ``{"deleted": rows, "functions": intake functions deleted}``.
    """
    table = boto3.resource("dynamodb").Table(os.environ["SYNC_JOB_TABLE"])
    lambda_client = boto3.client("lambda")
    s3control = boto3.client("s3control")
    job_pks: set[str] = set()
    kwargs: dict[str, Any] = {
        "IndexName": "GSI1",
        "KeyConditionExpression": Key("GSI1PK").eq(f"CONNECTOR#{connector_id}"),
        "ProjectionExpression": "PK",
        # Paged: every page is followed, so the bound only caps one read.
        "Limit": 100,
    }
    while True:
        page = table.query(**kwargs)
        job_pks.update(str(row["PK"]) for row in page.get("Items", []))
        if not page.get("LastEvaluatedKey"):
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    functions = 0
    for pk in sorted(job_pks):
        job = table.get_item(Key={"PK": pk, "SK": "INFO"}, ConsistentRead=True).get("Item")
        if job:
            functions += release_job(table, job, lambda_client=lambda_client, s3control=s3control)
    deleted = 0
    for pk in sorted(job_pks):
        query: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk),
            "ProjectionExpression": "PK, SK",
            "ConsistentRead": True,
            "Limit": 100,
        }
        while True:
            page = table.query(**query)
            rows = page.get("Items", [])
            if rows:
                with table.batch_writer() as batch:
                    for row in rows:
                        batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                deleted += len(rows)
            if not page.get("LastEvaluatedKey"):
                break
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return {"deleted": deleted, "functions": functions}


def handler(event: dict[str, Any], _context: Any) -> dict[str, int]:
    """``{"connectorId": ...}`` -> ``{"deleted": n, "functions": m}``."""
    connector_id = str(event.get("connectorId") or "")
    if not connector_id:
        raise ValueError("connectorId is required")
    return delete_sync_jobs(connector_id)
