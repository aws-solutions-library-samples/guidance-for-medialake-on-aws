"""Erase one tenant's rows from the ``authz-projection`` table. Pure over a table object.

The table's partition key has the tenant in the middle (``RESOURCE#{tenant}#{type}#{id}``),
so the rows cannot be found by key. Each row carries ``tenant_id`` and the table has a
tenant-scoped index (:data:`TENANT_INDEX`, hash ``tenant_id``, range ``PK``, keys only), so
the tenant's rows are read by one ``Query`` and never by a scan.

Progress is the index itself: a deleted row leaves it, so a run that stops early (out of
time, a throttled batch, a crash) and a fresh run that starts over find exactly what is
left. No separate checkpoint row exists to go stale. The tenant is erased only when a
``Query`` returns nothing, and a stale index read can only return keys that are already
gone, which delete as no-ops.

Before it deletes anything the run writes a tenant-erased marker row (:func:`mark_tenant_erased`).
The projection consumer refuses to write rows of a marked tenant, so a ``CollectionAccessChanged``
that arrives after the erasure cannot bring a row back.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from shared_utilities.event_constants import EventSources

TENANT_INDEX = "TenantIndex"
TENANT_ATTRIBUTE = "tenant_id"

#: The domain name this worker acknowledges with. It is in
#: ``audit.domain.erasure_verification.EXPECTED_ERASURE_DOMAINS``.
ERASURE_DOMAIN = "authz-projection"
ERASURE_CONTRACT_VERSION = "1"

#: The marker that stops the projection consumer from writing the tenant's rows again. It is
#: written before the first delete. The key is repeated in
#: ``workers/collection_access/projection_writer.py`` (each worker is its own code root) and
#: ``tests/auth/test_projection_tenant_erasure.py`` holds the two equal. It has no ``tenant_id``
#: attribute, so it is not in the tenant index and a run never deletes it. A tenant id is never
#: reused, so the marker stays.
ERASED_MARKER_PK_PREFIX = "TENANT_ERASED#"
ERASED_MARKER_SK = "MARKER"

#: Keys per ``Query`` page, and per delete batch (``BatchWriteItem`` takes at most 25).
PAGE_SIZE = 100


class ErasureIncomplete(RuntimeError):  # noqa: N818 - a state, not a fault: the run resumes
    """The run stopped before the tenant was empty. Redelivery resumes it."""


@dataclass
class TenantDataErased:
    """The acknowledgement the audit verifier waits for, one per expected domain."""

    tenant_id: str = ""
    domain: str = ERASURE_DOMAIN
    rows_deleted: int = 0
    erasure_contract_version: str = ERASURE_CONTRACT_VERSION
    source: str = field(default=EventSources.AUTH, init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }


def valid_tenant_id(tenant_id: Any) -> bool:
    """A non-empty id with no key separator, the same rule the writer applies."""
    return isinstance(tenant_id, str) and bool(tenant_id) and "#" not in tenant_id


def erased_marker_key(tenant_id: str) -> dict[str, str]:
    return {"PK": f"{ERASED_MARKER_PK_PREFIX}{tenant_id}", "SK": ERASED_MARKER_SK}


def mark_tenant_erased(table: Any, tenant_id: str, *, now: str | None = None) -> None:
    """Record that the tenant's erasure has started. Idempotent: the first time is kept."""
    try:
        table.put_item(
            Item={
                **erased_marker_key(tenant_id),
                "marked_at": now or datetime.now(UTC).isoformat(),
            },
            ConditionExpression="attribute_not_exists(PK)",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


def erase_tenant(
    table: Any,
    tenant_id: str,
    *,
    has_time: Callable[[], bool] = lambda: True,
) -> int:
    """Mark the tenant erased, then delete every row of it. Returns the keys this run deleted.

    Args:
        table: A boto3 DynamoDB ``Table`` resource.
        tenant_id: A valid tenant id (see :func:`valid_tenant_id`).
        has_time: Asked before each page. When it says no, the run stops.

    Raises:
        ErasureIncomplete: ``has_time`` said no while rows remained.
        botocore.exceptions.ClientError: Any DynamoDB failure; the caller retries.
    """
    if not valid_tenant_id(tenant_id):
        raise ValueError("tenant_id must be a non-empty string without '#'")
    # First, so that from here on the consumer writes nothing for this tenant; the rows it wrote
    # before are found by the queries below.
    mark_tenant_erased(table, tenant_id)
    deleted = 0
    while True:
        page = table.query(
            IndexName=TENANT_INDEX,
            KeyConditionExpression=Key(TENANT_ATTRIBUTE).eq(tenant_id),
            ProjectionExpression="PK, SK",
            Limit=PAGE_SIZE,
        )
        items = page.get("Items", [])
        if not items:
            # Nothing is left to read. ``LastEvaluatedKey`` can accompany an empty page
            # only for a filtered query, and this one has no filter.
            return deleted
        if not has_time():
            raise ErasureIncomplete(f"out of time after deleting {deleted} rows")
        with table.batch_writer() as batch:
            for item in items:
                batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
        deleted += len(items)
