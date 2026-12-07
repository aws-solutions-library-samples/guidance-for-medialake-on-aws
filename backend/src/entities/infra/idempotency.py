"""Batch idempotency records.

One control-table row per (tenant, actor, idempotency key), written in the
operation's own transaction (``ActivityContext.idempotency``), so an operation is
recorded as done exactly when its change commits. The row holds the canonical hash
of the operation as sent and, once known, a compact result for replay.

Same key and same input within 24 hours replays the result with no write and no
event; same key with different input is ``IDEMPOTENCY_MISMATCH``. After expiry
there is no replay guarantee: the row may still exist (DynamoDB TTL lags) but is
treated as absent, and the conditional write accepts it as free.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Final

import boto3
from domain.activity import IdempotencyClaim

from shared_utilities import entity_keys as ek

TTL_SECONDS: Final[int] = 24 * 3600

_resource: Any = None


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _table() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def request_hash(operation_type: str, payload: dict[str, Any]) -> str:
    """Canonical hash of an operation as the client sent it (``$ref`` unresolved)."""
    canonical = json.dumps(
        {"type": operation_type, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def claim(
    tenant_id: str, actor_id: str, key: str, *, digest: str, batch_id: str, now: float | None = None
) -> IdempotencyClaim:
    """A claim to commit with the operation's first write."""
    issued = int(now if now is not None else time.time())
    return IdempotencyClaim(
        item={
            **ek.idempotency_key(tenant_id, actor_id, key),
            "item_type": "batch_idempotency",
            "tenant_id": tenant_id,
            "actor_id": actor_id,
            "idempotency_key": key,
            "request_hash": digest,
            "batch_id": batch_id,
            "created_epoch": issued,
            "ttl": issued + TTL_SECONDS,
        }
    )


def get_many(
    tenant_id: str, actor_id: str, keys: list[str], *, now: float | None = None
) -> dict[str, dict[str, Any]]:
    """Live (unexpired) records for *keys*, by key. One ``BatchGetItem`` per 100."""
    cutoff = int(now if now is not None else time.time())
    by_key = {ek.idempotency_key(tenant_id, actor_id, k)["SK"]: k for k in keys}
    found: dict[str, dict[str, Any]] = {}
    table = _table()
    wanted = [ek.idempotency_key(tenant_id, actor_id, k) for k in dict.fromkeys(keys)]
    for start in range(0, len(wanted), 100):
        request: dict[str, Any] = {
            table.name: {"Keys": wanted[start : start + 100], "ConsistentRead": True}
        }
        while request:
            response = _dynamodb().batch_get_item(RequestItems=request)
            for item in response.get("Responses", {}).get(table.name, []):
                if int(item.get("ttl") or 0) >= cutoff:
                    found[by_key[str(item["SK"])]] = item
            request = response.get("UnprocessedKeys") or {}
    return found


def get(tenant_id: str, actor_id: str, key: str) -> dict[str, Any] | None:
    return get_many(tenant_id, actor_id, [key]).get(key)


def record_uncommitted(claim_: IdempotencyClaim) -> bool:
    """Write a claim whose operation committed nothing (it converged on existing state).

    Conditional like the in-transaction write; ``False`` if a live record exists.
    """
    from botocore.exceptions import ClientError

    try:
        _table().put_item(
            Item=claim_.item,
            ConditionExpression="attribute_not_exists(PK) OR #ttl < :now",
            ExpressionAttributeNames={"#ttl": "ttl"},
            ExpressionAttributeValues={":now": int(time.time())},
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise
    claim_.committed = True
    return True


def save_result(claim_: IdempotencyClaim, result: dict[str, Any]) -> None:
    """Attach the compact replay result after the operation committed.

    Best effort: the record already proves the operation ran, so a failure here
    only means a later replay answers ``replayed`` without the ids.
    """
    item = claim_.item
    _table().update_item(
        Key={"PK": item["PK"], "SK": item["SK"]},
        UpdateExpression="SET #r = :r",
        ConditionExpression="request_hash = :h",
        ExpressionAttributeNames={"#r": "result"},
        ExpressionAttributeValues={":r": result, ":h": item["request_hash"]},
    )
