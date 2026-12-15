"""Failed sync objects, one row per key under the sync's job, so they can be listed
and retried without rescanning the bucket.

Rows live in the sync job table next to the job's ``INFO`` row:
``PK = JOB#{job}``, ``SK = FAILED#{sha256(key)[:40]}`` (S3 keys run to 1,024 bytes,
too long for a sort key), with ``key``, ``reason``, ``status`` (``failed`` or
``retrying``), ``attempts`` and ``failed_at``. A key that succeeds on retry is
deleted; one that fails again goes back to ``failed`` with its attempt counted.
"""

from __future__ import annotations

import hashlib
import time as _time
import uuid as _uuid
from collections import Counter as _Counter
from concurrent.futures import ThreadPoolExecutor as _Pool
from datetime import UTC, datetime
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

PREFIX = "FAILED#"


def sort_key(object_key: str) -> str:
    return PREFIX + hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:40]


def _now(now: str | None) -> str:
    return now or datetime.now(UTC).isoformat()


def record(table: Any, job_id: str, failures: dict[str, str], *, now: str | None = None) -> None:
    """Record first failures (``{key: reason}``) for a job."""
    if not failures:
        return
    at = _now(now)
    with table.batch_writer() as writer:
        for key, reason in failures.items():
            writer.put_item(
                Item={
                    "PK": f"JOB#{job_id}",
                    "SK": sort_key(key),
                    "key": key,
                    "reason": reason[:500],
                    "status": "failed",
                    "attempts": 1,
                    "failed_at": at,
                }
            )


def record_retry_failure(
    table: Any, job_id: str, key: str, reason: str, *, now: str | None = None
) -> int:
    """Record one failure and answer the row's attempt count (``1`` for a new row)."""
    response = table.update_item(
        Key={"PK": f"JOB#{job_id}", "SK": sort_key(key)},
        UpdateExpression=(
            "SET #s = :failed, reason = :reason, failed_at = :at, "
            "attempts = if_not_exists(attempts, :zero) + :one, #k = :key"
        ),
        ExpressionAttributeNames={"#s": "status", "#k": "key"},
        ExpressionAttributeValues={
            ":failed": "failed",
            ":reason": reason[:500],
            ":at": _now(now),
            ":zero": 0,
            ":one": 1,
            ":key": key,
        },
        ReturnValues="UPDATED_NEW",
    )
    attributes = response.get("Attributes") if isinstance(response, dict) else None
    try:
        return int((attributes or {}).get("attempts") or 0)
    except (TypeError, ValueError):
        return 0


class SyncJobGone(RuntimeError):
    """The sync's job row is deleted or cancelled: no failure row may be written for it."""


def _job_row_key(job_id: str) -> dict[str, str]:
    return {"PK": f"JOB#{job_id}", "SK": "INFO"}


def record_failure_of_live_job(
    table: Any, job_id: str, key: str, reason: str, *, now: str | None = None
) -> int:
    """:func:`record_retry_failure` that writes only while the job row exists and is not
    ``cancelled``, in one transaction with a condition check on that row.

    A tenant erasure cancels a sync and then deletes the job's partition; a report in
    flight at that moment would otherwise write a row after the delete. The check and the
    write are atomic, so no row can appear once the job is cancelled or gone. Raises
    :class:`SyncJobGone` then. Answers ``1`` for a first failure of the key, else the
    attempt count read before the write (a transaction returns no values; the count only
    feeds the job's error tally).

    shortcut: the prior attempt count is a separate read, so two concurrent reports of
    the same key can both count a first failure; upgrade if the error tally must be exact.
    """
    row_key = {"PK": f"JOB#{job_id}", "SK": sort_key(key)}
    existing = table.get_item(Key=row_key, ConsistentRead=True, ProjectionExpression="attempts")
    previous = int((existing.get("Item") or {}).get("attempts") or 0)
    try:
        table.meta.client.transact_write_items(
            TransactItems=[
                {
                    "ConditionCheck": {
                        "TableName": table.name,
                        "Key": _job_row_key(job_id),
                        "ConditionExpression": "attribute_exists(PK) AND #s <> :cancelled",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": {":cancelled": "cancelled"},
                    }
                },
                {
                    "Update": {
                        "TableName": table.name,
                        "Key": row_key,
                        "UpdateExpression": (
                            "SET #s = :failed, reason = :reason, failed_at = :at, "
                            "attempts = if_not_exists(attempts, :zero) + :one, #k = :key"
                        ),
                        "ExpressionAttributeNames": {"#s": "status", "#k": "key"},
                        "ExpressionAttributeValues": {
                            ":failed": "failed",
                            ":reason": reason[:500],
                            ":at": _now(now),
                            ":zero": 0,
                            ":one": 1,
                            ":key": key,
                        },
                    }
                },
            ]
        )
    except ClientError as err:
        reasons = err.response.get("CancellationReasons") or []
        if (
            err.response.get("Error", {}).get("Code") == "TransactionCanceledException"
            and reasons
            and reasons[0].get("Code") == "ConditionalCheckFailed"
        ):
            raise SyncJobGone(job_id) from err
        raise
    return previous + 1


def clear(table: Any, job_id: str, keys: list[str]) -> None:
    if not keys:
        return
    with table.batch_writer() as writer:
        for key in keys:
            writer.delete_item(Key={"PK": f"JOB#{job_id}", "SK": sort_key(key)})


def _query(table: Any, job_id: str, limit: int, start: dict | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(f"JOB#{job_id}") & Key("SK").begins_with(PREFIX),
        "Limit": limit,
    }
    if start:
        kwargs["ExclusiveStartKey"] = start
    return table.query(**kwargs)


def list_page(
    table: Any, job_id: str, *, limit: int = 100, start: dict | None = None
) -> dict[str, Any]:
    resp = _query(table, job_id, limit, start)
    return {
        "items": [
            {
                "key": i.get("key"),
                "reason": i.get("reason"),
                "status": i.get("status"),
                "attempts": int(i.get("attempts") or 1),
                "failedAt": i.get("failed_at"),
            }
            for i in resp.get("Items", [])
        ],
        "next": resp.get("LastEvaluatedKey"),
    }


def _claim(table: Any, job_id: str, sk: str, now: str) -> bool:
    try:
        table.update_item(
            Key={"PK": f"JOB#{job_id}", "SK": sk},
            UpdateExpression="SET #s = :retrying, retried_at = :at",
            ConditionExpression="#s = :failed",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":retrying": "retrying", ":failed": "failed", ":at": now},
        )
        return True
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def claim_for_retry(
    table: Any,
    job_id: str,
    *,
    keys: list[str] | None = None,
    limit: int = 1000,
    now: str | None = None,
) -> tuple[list[str], bool]:
    """Mark up to ``limit`` failed rows ``retrying`` and return their keys.

    With ``keys``, only those. Returns ``(claimed, more)``: ``more`` is True when
    failed rows remain beyond this call. A row already ``retrying`` is not taken
    again, so pressing retry twice never queues a key twice.
    """
    at = _now(now)
    claimed: list[str] = []
    if keys is not None:
        for key in keys[:limit]:
            item = table.get_item(Key={"PK": f"JOB#{job_id}", "SK": sort_key(key)}).get("Item")
            if item and item.get("status") == "failed" and _claim(table, job_id, item["SK"], at):
                claimed.append(item["key"])
        return claimed, False
    start: dict | None = None
    while len(claimed) < limit:
        resp = _query(table, job_id, 200, start)
        for item in resp.get("Items", []):
            if len(claimed) >= limit:
                return claimed, True
            if item.get("status") == "failed" and _claim(table, job_id, item["SK"], at):
                claimed.append(item["key"])
        start = resp.get("LastEvaluatedKey")
        if not start:
            return claimed, False
    return claimed, True


# --- At scale: summary, filtered pages, parallel claims, background runs ------


#: The one background retry run of a job (``RUN#`` is not a ``FAILED#`` row).
RUN_SK = "RUN#retry"

#: Parallel conditional claims (one UpdateItem each).
_CLAIM_WORKERS = 16


class RunInProgress(RuntimeError):
    """A background retry is already running for this sync."""


def _top_prefix(key: str) -> str:
    head, sep, _rest = key.partition("/")
    return f"{head}/" if sep else ""


def summarize(
    table: Any, job_id: str, *, budget_seconds: float = 10.0, top: int = 20
) -> dict[str, Any]:
    """Counts of a job's failed objects by status, reason and top-level prefix.

    Reads only key, reason and status. Stops after ``budget_seconds`` (an API call
    must answer in time) and says so with ``complete: False``.
    """
    deadline = _time.monotonic() + budget_seconds
    status: _Counter[str] = _Counter()
    reason: _Counter[str] = _Counter()
    reason_failed: _Counter[str] = _Counter()
    prefix: _Counter[str] = _Counter()
    prefix_failed: _Counter[str] = _Counter()
    start: dict | None = None
    complete = False
    while True:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"JOB#{job_id}") & Key("SK").begins_with(PREFIX),
            "ProjectionExpression": "#k, reason, #s",
            "ExpressionAttributeNames": {"#k": "key", "#s": "status"},
        }
        if start:
            kwargs["ExclusiveStartKey"] = start
        resp = table.query(**kwargs)
        for item in resp.get("Items", []):
            st = item.get("status", "failed")
            r = item.get("reason", "unknown")
            p = _top_prefix(item.get("key", ""))
            status[st] += 1
            reason[r] += 1
            prefix[p] += 1
            if st == "failed":
                reason_failed[r] += 1
                prefix_failed[p] += 1
        start = resp.get("LastEvaluatedKey")
        if not start:
            complete = True
            break
        if _time.monotonic() >= deadline:
            break
    return {
        "total": sum(status.values()),
        "byStatus": dict(status),
        "byReason": [
            {"reason": r, "count": c, "failed": reason_failed[r]}
            for r, c in reason.most_common(top)
        ],
        "byPrefix": [
            {"prefix": p, "count": c, "failed": prefix_failed[p]}
            for p, c in prefix.most_common(top)
        ],
        "complete": complete,
    }


def page_failed(
    table: Any,
    job_id: str,
    *,
    reason: str | None = None,
    prefix: str | None = None,
    start: dict | None = None,
    limit: int = 1000,
) -> tuple[list[str], dict | None]:
    """One page of failed (not retrying) keys, filtered by exact reason and key prefix."""
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(f"JOB#{job_id}") & Key("SK").begins_with(PREFIX),
        "Limit": limit,
    }
    if start:
        kwargs["ExclusiveStartKey"] = start
    resp = table.query(**kwargs)
    keys = [
        i["key"]
        for i in resp.get("Items", [])
        if i.get("status") == "failed"
        and (reason is None or i.get("reason") == reason)
        and (not prefix or str(i.get("key", "")).startswith(prefix))
    ]
    return keys, resp.get("LastEvaluatedKey")


def record_each(
    table: Any, job_id: str, failures: dict[str, str], *, now: str | None = None
) -> int:
    """Record failures one ``UpdateItem`` each, in parallel: a first failure makes its row
    with one attempt, a failed retry counts one more.

    For a caller granted single-row writes only (the API, reporting a worker sync):
    unlike :func:`record`, no ``BatchWriteItem``. Answers how many keys had no row before
    (a first failure), which is how many the job's error count grows by.

    Each write is conditional on the job row (:func:`record_failure_of_live_job`): a job
    that is cancelled or gone refuses it with :class:`SyncJobGone`.
    """
    at = _now(now)

    def _one(item: tuple[str, str]) -> int:
        return record_failure_of_live_job(table, job_id, item[0], item[1], now=at)

    with _Pool(max_workers=min(_CLAIM_WORKERS, max(len(failures), 1))) as pool:
        attempts = list(pool.map(_one, failures.items()))
    return sum(1 for count in attempts if count == 1)


def clear_each(table: Any, job_id: str, keys: list[str]) -> int:
    """Delete recovered rows one ``DeleteItem`` each, in parallel (no ``BatchWriteItem``).
    Answers how many rows existed, which is how many the job's error count shrinks by."""

    def _one(key: str) -> int:
        response = table.delete_item(
            Key={"PK": f"JOB#{job_id}", "SK": sort_key(key)}, ReturnValues="ALL_OLD"
        )
        return 1 if isinstance(response, dict) and response.get("Attributes") else 0

    with _Pool(max_workers=min(_CLAIM_WORKERS, max(len(keys), 1))) as pool:
        return sum(pool.map(_one, keys))


def claim_keys(table: Any, job_id: str, keys: list[str], *, now: str | None = None) -> list[str]:
    """Claim (failed -> retrying) many keys in parallel; returns those this call won."""
    at = _now(now)

    def _one(key: str) -> str | None:
        return key if _claim(table, job_id, sort_key(key), at) else None

    with _Pool(max_workers=min(_CLAIM_WORKERS, max(len(keys), 1))) as pool:
        return [k for k in pool.map(_one, keys) if k]


def start_run(
    table: Any,
    job_id: str,
    *,
    reason: str | None,
    prefix: str | None,
    by: str,
    now: str | None = None,
) -> dict[str, Any]:
    """Record a background retry run; refused while one is running for this sync."""
    run_id = str(_uuid.uuid4())
    item: dict[str, Any] = {
        "PK": f"JOB#{job_id}",
        "SK": RUN_SK,
        "run_id": run_id,
        "status": "running",
        "queued": 0,
        "scanned": 0,
        "started_at": _now(now),
        "started_by": by,
    }
    if reason:
        item["reason"] = reason
    if prefix:
        item["prefix"] = prefix
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) OR #s <> :running",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":running": "running"},
        )
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise RunInProgress("a retry is already running for this sync") from err
        raise
    return {"runId": run_id, "reason": reason, "prefix": prefix}


def add_run_progress(table: Any, job_id: str, run_id: str, *, queued: int, scanned: int) -> None:
    table.update_item(
        Key={"PK": f"JOB#{job_id}", "SK": RUN_SK},
        UpdateExpression="SET queued = queued + :q, scanned = scanned + :s, updated_at = :at",
        ConditionExpression="run_id = :run",
        ExpressionAttributeValues={":q": queued, ":s": scanned, ":at": _now(None), ":run": run_id},
    )


def finish_run(
    table: Any, job_id: str, run_id: str, *, status: str, error: str | None = None
) -> None:
    values: dict[str, Any] = {":status": status, ":at": _now(None), ":run": run_id}
    update = "SET #s = :status, finished_at = :at"
    if error:
        update += ", #e = :err"
        values[":err"] = error[:500]
    table.update_item(
        Key={"PK": f"JOB#{job_id}", "SK": RUN_SK},
        UpdateExpression=update,
        ConditionExpression="run_id = :run",
        ExpressionAttributeNames={"#s": "status", **({"#e": "error"} if error else {})},
        ExpressionAttributeValues=values,
    )


def get_run(table: Any, job_id: str) -> dict[str, Any] | None:
    item = table.get_item(Key={"PK": f"JOB#{job_id}", "SK": RUN_SK}).get("Item")
    if not item:
        return None
    return {
        "runId": item.get("run_id"),
        "status": item.get("status"),
        "queued": int(item.get("queued") or 0),
        "scanned": int(item.get("scanned") or 0),
        "reason": item.get("reason"),
        "prefix": item.get("prefix"),
        "startedAt": item.get("started_at"),
        "finishedAt": item.get("finished_at"),
        "error": item.get("error"),
    }
