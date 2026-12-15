"""Whether a sync job is still wanted: the check every stage of a sync makes before it
writes on the job's behalf.

A tenant erasure (or a user) can end a sync while objects of it are still queued: the
sync-job row is then ``cancelled`` or already deleted with the connector. The stages
that follow the engine (the work-queue consumer, the relay) drop such an object quietly
instead of writing assets for a connector that is being, or has been, torn down.
"""

from __future__ import annotations

from typing import Any

#: Statuses after which a job's queued objects are dropped, not processed.
STOPPED_STATUSES = frozenset({"cancelled"})


def is_live(table: Any, job_id: str, *, consistent: bool = False) -> bool:
    """False when the job row is gone or cancelled.

    Fails open: a read error means "live", so a DynamoDB hiccup never drops real work
    (the next object asks again).
    """
    if not job_id:
        return True
    try:
        item = table.get_item(
            Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
            ConsistentRead=consistent,
            ProjectionExpression="#s",
            ExpressionAttributeNames={"#s": "status"},
        ).get("Item")
    except Exception:  # noqa: BLE001 - fail open, see above
        return True
    return item is not None and item.get("status") not in STOPPED_STATUSES
