"""Generic conditional writer for projection rows. Knows nothing about resource types.

One transaction per event. Its put keeps the newest row:

* a missing row is always written;
* otherwise the row is replaced only when ``version`` is higher, or ``version`` is equal
  and ``path_version`` is higher (a path-only rewrite may not bump ``version``);
* a ``purged`` row is terminal: nothing replaces it, and an incoming ``purged`` row
  replaces any live row whatever its version, so a purge cannot lose to a stale write
  and a stale write cannot undo a purge.

Every row carries ``tenant_id``. It is the hash key of the table's tenant index, which the
tenant-erasure worker reads to delete a tenant's rows; a row without it would escape erasure,
so the writer refuses one.

The transaction's second action checks that the tenant has no erasure marker
(``TENANT_ERASED#{tenant}``, written by the erasure worker before it deletes anything). A late
event of an erased tenant therefore cannot recreate a row, even when it races the erasure:
the outcome is :attr:`WriteOutcome.ERASED`, which the caller counts as handled because a retry
could not change the answer.

Every transaction reads that one marker item, so two events applied at the same moment (a
create and its grant, say) cancel each other with ``TransactionConflict``. That is transient and
clears in milliseconds, so the writer retries it in process a few times with a short jittered
back-off. Handing it back to the queue instead cost the visibility timeout (tens of seconds) and
left a new collection unreadable through the authorizer for that long.

A failed put condition is not an error. It means the event is older than, or the same as,
what the table holds, which is exactly what a replay or an out-of-order pair looks like.
"""

from __future__ import annotations

import random
import time
from enum import StrEnum
from typing import Any

from botocore.exceptions import ClientError

TERMINAL_STATUS = "purged"

#: The marker the tenant-erasure worker writes before it deletes a tenant's rows. The key is
#: repeated in ``workers/tenant_erasure/projection_erasure.py`` (each worker is its own code
#: root) and ``tests/auth/test_projection_tenant_erasure.py`` holds the two equal. The marker
#: has no ``tenant_id`` attribute, so it is not in the tenant index and erasure never deletes it.
ERASED_MARKER_PK_PREFIX = "TENANT_ERASED#"
ERASED_MARKER_SK = "MARKER"

_CONDITION_FAILED = "ConditionalCheckFailed"
_TRANSACTION_CANCELED = "TransactionCanceledException"

#: In-process retries of a transaction that lost a ``TransactionConflict``: attempts and the
#: base of the back-off in seconds (50 ms, 100 ms, 200 ms, 400 ms, each plus up to 50% jitter).
CONFLICT_ATTEMPTS = 5
CONFLICT_BACKOFF_SECONDS = 0.05
_CONFLICT = "TransactionConflict"

_NEWER = "(#version < :version OR (#version = :version AND #path_version < :path_version))"
_NOT_TERMINAL = "#status <> :terminal"
_NAMES = {
    "#version": "version",
    "#path_version": "path_version",
    "#status": "status",
}


class WriteOutcome(StrEnum):
    WRITTEN = "written"
    STALE = "stale"
    ERASED = "erased"


def erased_marker_key(tenant_id: str) -> dict[str, str]:
    """The key of the tenant's erasure marker."""
    return {"PK": f"{ERASED_MARKER_PK_PREFIX}{tenant_id}", "SK": ERASED_MARKER_SK}


def write_row(table: Any, row: dict[str, Any], *, now: str) -> WriteOutcome:
    """Write ``row`` unless the table holds the same or a newer one, or the tenant is erased.

    Args:
        table: A boto3 DynamoDB ``Table`` resource (its client takes plain Python values).
        row: Must carry ``PK``, ``SK``, ``tenant_id``, ``version``, ``path_version`` and
            ``status``.
        now: ISO-8601 time stored as ``updated_at``.

    Raises:
        botocore.exceptions.ClientError: Any DynamoDB failure other than the
            conditions. The caller retries those.
    """
    tenant_id = row.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise ValueError("a projection row must carry tenant_id (the tenant index key)")
    values: dict[str, Any] = {":terminal": TERMINAL_STATUS}
    if row["status"] == TERMINAL_STATUS:
        condition = f"attribute_not_exists(PK) OR {_NOT_TERMINAL}"
    else:
        condition = f"attribute_not_exists(PK) OR ({_NOT_TERMINAL} AND {_NEWER})"
        values.update({":version": row["version"], ":path_version": row["path_version"]})

    names = {k: v for k, v in _NAMES.items() if k in condition}
    items = [
        {
            "Put": {
                "TableName": table.name,
                "Item": {**row, "updated_at": now},
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": values,
            }
        },
        {
            "ConditionCheck": {
                "TableName": table.name,
                "Key": erased_marker_key(tenant_id),
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        },
    ]
    for attempt in range(1, CONFLICT_ATTEMPTS + 1):
        try:
            table.meta.client.transact_write_items(TransactItems=items)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == _TRANSACTION_CANCELED:
                reasons = exc.response.get("CancellationReasons") or []
                codes = [(reason or {}).get("Code") for reason in reasons]
                if len(codes) > 1 and codes[1] == _CONDITION_FAILED:
                    return WriteOutcome.ERASED
                if codes and codes[0] == _CONDITION_FAILED:
                    return WriteOutcome.STALE
                if _is_conflict(exc, codes) and attempt < CONFLICT_ATTEMPTS:
                    delay = CONFLICT_BACKOFF_SECONDS * 2 ** (attempt - 1)
                    time.sleep(delay * (1 + random.random() / 2))  # noqa: S311 - jitter only
                    continue
            raise
        return WriteOutcome.WRITTEN
    raise AssertionError("unreachable: the last attempt returns or raises")  # pragma: no cover


def _is_conflict(exc: ClientError, codes: list[Any]) -> bool:
    """Whether the cancellation is a transient conflict with a concurrent transaction.

    The SDK exposes the reasons as ``CancellationReasons``; when it does not, the message ends
    with the bracketed reason list (``[None, TransactionConflict]``).
    """
    return _CONFLICT in codes or (not codes and _CONFLICT in str(exc))
