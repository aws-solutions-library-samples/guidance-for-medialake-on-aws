"""DynamoDB job rows of saved-match backfills, and the queue that drives them.

The rows live in the saved-match table, beside the saved matches, under a sort key the
registrar's stream filter (``SAVEDMATCH#``) does not match:

    PK = TENANT#{tenant_id}   SK = BACKFILL#{owner_ref}   the current job of that saved match

One row per saved match: a new job (a newer version, or a retry) replaces it, and the old
job's ``backfill_id`` no longer matches. Every later write of a worker is conditional on the
``backfill_id``, the state and the ``seq`` it read, so a superseded or duplicate worker's write
fails instead of moving the checkpoint of the new job.

Continuation messages: the job is driven by an SQS queue. Each message names a job
(``tenant_id``, ``owner_ref``, ``backfill_id``) and a worker handles a bounded slice of it,
then sends the next message. A worker killed mid-slice leaves its message to reappear after the
visibility timeout, and the next worker resumes from the checkpoint.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from botocore.exceptions import ClientError
from domain.saved_match import SavedMatchRecord, SavedMatchVersionConflict
from domain.saved_match_backfill import BackfillJob, BackfillState, new_backfill_id
from infra.saved_match_store import _table, pk

from shared_utilities.sqs_send import send_message

QUEUE_ENV_VAR = "SEARCH_SAVED_MATCH_BACKFILL_QUEUE_URL"
SK_PREFIX = "BACKFILL#"

_sqs = None


def sk(owner_ref: str) -> str:
    return f"{SK_PREFIX}{owner_ref}"


def _to_job(item: dict[str, Any]) -> BackfillJob:
    return BackfillJob(
        tenant_id=str(item["tenant_id"]),
        owner_ref=str(item["owner_ref"]),
        saved_match_id=str(item["saved_match_id"]),
        target=str(item["target"]),
        saved_match_version=int(item["saved_match_version"]),
        backfill_id=str(item["backfill_id"]),
        state=str(item["state"]),
        after=item.get("after_doc_id") or None,
        pit_id=item.get("pit_id") or None,
        hit_count=int(item.get("hit_count", 0)),
        seq=int(item.get("seq", 0)),
        reason=str(item.get("reason", "")),
    )


def _is_conflict(exc: ClientError) -> bool:
    return exc.response["Error"]["Code"] == "ConditionalCheckFailedException"


def start(record: SavedMatchRecord, now: str, *, backfill_id: str | None = None) -> BackfillJob:
    """Write a new ``running`` job for ``record``, replacing the saved match's current one.

    The job it replaces, running or not, is superseded: its worker's next write fails.

    Raises:
        SavedMatchVersionConflict: the row belongs to a job of a higher saved match version.
    """
    job = BackfillJob(
        tenant_id=record.tenant_id,
        owner_ref=record.owner_ref,
        saved_match_id=record.saved_match_id,
        target=record.target,
        saved_match_version=record.saved_match_version,
        backfill_id=backfill_id or new_backfill_id(),
    )
    try:
        _table().put_item(
            Item={
                "PK": pk(job.tenant_id),
                "SK": sk(job.owner_ref),
                "tenant_id": job.tenant_id,
                "owner_ref": job.owner_ref,
                "saved_match_id": job.saved_match_id,
                "target": job.target,
                "saved_match_version": job.saved_match_version,
                "backfill_id": job.backfill_id,
                "state": job.state,
                "hit_count": 0,
                "seq": 0,
                "started_at": now,
                "updated_at": now,
            },
            ConditionExpression="attribute_not_exists(PK) OR saved_match_version <= :v",
            ExpressionAttributeValues={":v": job.saved_match_version},
        )
    except ClientError as exc:
        if _is_conflict(exc):
            raise SavedMatchVersionConflict(
                "A backfill of a newer version of this saved match exists.",
                get(record.tenant_id, record.owner_ref).saved_match_version,  # type: ignore[union-attr]
            ) from exc
        raise
    return job


def get(tenant_id: str, owner_ref: str) -> BackfillJob | None:
    """The saved match's current job, read consistently, or ``None``."""
    response = _table().get_item(
        Key={"PK": pk(tenant_id), "SK": sk(owner_ref)}, ConsistentRead=True
    )
    item = response.get("Item")
    return _to_job(item) if item else None


def delete(tenant_id: str, owner_ref: str) -> None:
    """Remove the saved match's job row. A missing row is fine, so a repeat is harmless.

    Deleting a saved match removes its own row only; without this the job row (cursor, open PIT
    id, hit count) stayed behind for good, because nothing else reads or sweeps it.
    """
    _table().delete_item(Key={"PK": pk(tenant_id), "SK": sk(owner_ref)})


def _guarded_update(
    job: BackfillJob,
    *,
    expected_state: str,
    sets: dict[str, Any],
    now: str,
) -> BackfillJob | None:
    names = {"#state": "state", "#seq": "seq"}
    values: dict[str, Any] = {
        ":id": job.backfill_id,
        ":state": expected_state,
        ":seq": job.seq,
        ":one": 1,
        ":now": now,
    }
    parts = ["#seq = #seq + :one", "updated_at = :now"]
    for index, (key, value) in enumerate(sets.items()):
        names[f"#k{index}"] = key
        values[f":v{index}"] = value
        parts.append(f"#k{index} = :v{index}")
    try:
        response = _table().update_item(
            Key={"PK": pk(job.tenant_id), "SK": sk(job.owner_ref)},
            UpdateExpression="SET " + ", ".join(parts),
            ConditionExpression="backfill_id = :id AND #state = :state AND #seq = :seq",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if _is_conflict(exc):
            return None
        raise
    return _to_job(response["Attributes"])


class DynamoBackfillStore:
    """:class:`domain.saved_match_backfill.BackfillStore` over the saved-match table."""

    def __init__(self, clock) -> None:
        self._clock = clock

    def get(self, tenant_id: str, owner_ref: str) -> BackfillJob | None:
        return get(tenant_id, owner_ref)

    def checkpoint(
        self, job: BackfillJob, *, after: str | None, pit_id: str | None, hits: int
    ) -> BackfillJob | None:
        sets: dict[str, Any] = {"hit_count": job.hit_count + hits}
        if after is not None:
            sets["after_doc_id"] = after
        if pit_id is not None:
            sets["pit_id"] = pit_id
        return _guarded_update(
            job, expected_state=BackfillState.RUNNING, sets=sets, now=self._clock()
        )

    def transition(
        self, job: BackfillJob, to_state: str, *, reason: str = ""
    ) -> BackfillJob | None:
        sets: dict[str, Any] = {"state": to_state}
        if reason:
            sets["reason"] = reason[:500]
        return _guarded_update(job, expected_state=job.state, sets=sets, now=self._clock())


def _queue():
    global _sqs
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def enqueue(job: BackfillJob, *, delay_seconds: int = 0) -> None:
    """Send the message that makes a worker run (the next slice of) ``job``."""
    send_message(
        os.environ[QUEUE_ENV_VAR],
        {
            "tenant_id": job.tenant_id,
            "owner_ref": job.owner_ref,
            "backfill_id": job.backfill_id,
        },
        tenant_id=job.tenant_id,
        delay_seconds=delay_seconds,
        client=_queue(),
    )
