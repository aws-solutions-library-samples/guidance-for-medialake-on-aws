"""Assets tenant erasure: the assets domain's subscriber to the tenant cascade delete.

When a tenant deletion is approved, the tenants domain publishes
``media-lake.tenants`` / ``TenantDeletionRequested``. This worker erases what the assets
domain holds for that tenant and acknowledges with ``TenantDataErased``
(``domain="assets"``) so audit's erasure verification can confirm completion.

**Rows.** Every item whose partition key is ``TENANT#{tenant}`` or starts with
``TENANT#{tenant}#`` in the three tables the domain owns: the assets table (asset
``META``/``REP``/``REPHIST``/``EMB``/``REPSTATE`` and lane partitions, ``SEQ`` rows,
``LOCPTR`` pointers, ``HASHCLAIM`` claims, storage roots, embedded config), the
duplicate-review store and the download-jobs table. None of them has a tenant index and the
asset ids are not known up front, so each table is read once by key prefix, a page at a time
(``shared_utilities.tenant_erasure``), with the position saved in a checkpoint row.

**Files.** Only what Media Lake itself keeps for the tenant, found by prefix and never by
what a row says:

* the derived bucket's ``tenant/{tenant}/`` (proxies, thumbnails, display renditions and the
  other files pipelines publish for the tenant's assets), and
* the downloads bucket's ``tenants/{tenant}/downloads/`` (the zips of download jobs).

The tenant's connector buckets are the customer's own storage: a connector catalogues media
that lives there, so nothing in them is ever listed or deleted. The platform upload and
pipeline working buckets belong to the uploads and pipelines domains.

**Search.** The asset and segment documents live in the tenant's per-tenant content
indexes, which the indexes domain deletes on the same event; they are not touched here.
Deleting the lane rows does reach the segment indexer's stream, whose deletes tolerate an
index that is already gone.

Cheap tables first and the assets table last: when time runs short the position of the
table being swept is saved and the same event is queued again, and a continuation repeats
the quick phases rather than the long one. **Closing pass.** An index event for one of the tenant's assets can still be in flight when
its rows go, and the indexer allocates the asset's ``SEQ`` row before it reads the asset. The
indexer deletes the row it allocated when it finds no asset rows, but a row written before the
asset rows were deleted can sit behind the first sweep's position. After the first sweep of
the assets table has finished, no asset row is left, so every allocation from then on ends in
that deletion; a second sweep, run before the ack, removes the rows written earlier. A marker
row records that the first sweep is done, so a continuation does not repeat it.

The ack is published only after everything is
deleted, and a bus that does not accept it fails the record. Everything here is idempotent.
The ``default`` tenant is never erased.
"""

from __future__ import annotations

import os
import random
import time
from collections.abc import Callable
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.events import TenantDataErased
from infra import keys

from shared_utilities import tenant_erasure

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["handler"]

#: ``DeleteObjects`` accepts at most this many keys per call.
_DELETE_BATCH = 1000
#: Seconds kept back from the invocation for the requeue and the ack.
_MARGIN_SECONDS = 30.0

#: The tables swept, cheapest first; the assets table last.
_TABLE_ENV = (
    "DOWNLOAD_JOBS_TABLE_NAME",
    "DUPLICATE_REVIEW_TABLE_NAME",
    "ASSETS_TABLE_NAME",
)


class ErasureIncomplete(Exception):
    """A phase ran out of time; the erasure continues on a fresh message."""


class FilesNotDeleted(RuntimeError):
    """S3 refused to delete some of the tenant's files."""


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


def _table(env_name: str) -> Any:
    name = os.environ.get(env_name, "")
    if not name:
        # Fail loud so the retry and the DLQ engage.
        raise RuntimeError(f"{env_name} is not configured; cannot erase the tenant's assets")
    return boto3.resource("dynamodb").Table(name)


def _bucket(env_name: str) -> str:
    name = os.environ.get(env_name, "")
    if not name:
        raise RuntimeError(f"{env_name} is not configured; cannot erase the tenant's files")
    return name


def _owned_prefixes(tenant_id: str) -> list[tuple[str, str]]:
    """``(bucket, prefix)`` pairs Media Lake owns for the tenant, nothing else.

    A tenant id containing ``/`` would make a prefix reach into another tenant's
    namespace, so one is refused outright.
    """
    if not tenant_id or "/" in tenant_id:
        raise ValueError(f"refusing to erase files for tenant id {tenant_id!r}")
    return [
        (_bucket("DERIVED_BUCKET_NAME"), f"tenant/{tenant_id}/"),
        (_bucket("DOWNLOADS_BUCKET_NAME"), f"tenants/{tenant_id}/downloads/"),
    ]


def erase_prefix(s3: Any, bucket: str, prefix: str, *, time_left: Callable[[], float]) -> int:
    """Delete every object under ``prefix``; return how many.

    Lists a page, deletes it, lists again from the start: a deleted key is gone from the
    next listing, so a continuation needs no saved position. Raises
    :class:`ErasureIncomplete` when time runs short and :class:`FilesNotDeleted` if S3
    refuses a key (an unversioned bucket deletes an absent key without error).
    """
    if not prefix.endswith("/") or prefix.count("/") < 2:
        raise ValueError(f"refusing to delete under the broad prefix {prefix!r}")
    deleted = 0
    while True:
        if time_left() < _MARGIN_SECONDS:
            raise ErasureIncomplete(prefix)
        page = s3.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=_DELETE_BATCH)
        keys = [obj["Key"] for obj in page.get("Contents") or []]
        if not keys:
            return deleted
        response = s3.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in keys], "Quiet": True},
        )
        errors = response.get("Errors") or []
        if errors:
            quoted = [f"{e.get('Key')}: {e.get('Code')}" for e in errors[:5]]
            raise FilesNotDeleted(f"S3 refused {len(errors)} of {len(keys)} keys: {quoted}")
        deleted += len(keys)


#: Marker (sort key under the sweep's checkpoint partition) saying the first sweep of the
#: assets table finished; the closing pass is the one still to run.
_SWEPT_SK = "SWEPT"
#: Checkpoint of the closing pass, apart from the first sweep's.
_CLOSING_SK = "SCAN-CLOSING"


def _swept_key(tenant_id: str) -> dict[str, str]:
    return {"PK": f"{tenant_erasure.CHECKPOINT_PK_PREFIX}{tenant_id}", "SK": _SWEPT_SK}


def _closing_pass(tenant_id: str, time_left: Callable[[], float]) -> tuple[int, bool]:
    """Sweep the assets table again; return ``(rows, complete)``. Removes the marker when done."""
    table = _table("ASSETS_TABLE_NAME")
    result = tenant_erasure.erase_tenant_rows(
        table,
        tenant_id,
        time_left=time_left,
        margin_seconds=_MARGIN_SECONDS,
        checkpoint_sk=_CLOSING_SK,
    )
    if result.complete:
        table.delete_item(Key=_swept_key(tenant_id))
        # Last: the rows are gone by now, so an indexer that no longer sees the marker
        # finds no asset rows either (see ``AssetRepository.tenant_erasing``).
        table.delete_item(Key=keys.tenant_erasing_key(tenant_id))
    return result.total_deleted, result.complete


#: Tries of one marker write that collides with a storage-root transaction.
_MARKER_TRIES = 6


def _put_marker(table: Any, item: dict[str, Any]) -> None:
    """Write a marker row, retrying a ``TransactionConflict``.

    The storage-root projection writes a root in a transaction that condition-checks these
    very rows, so a marker written while one is in flight is refused with a conflict (seen
    live: the whole erasure then waited 30 minutes for its SQS retry). A short jittered
    retry lets the in-flight transaction finish; it either wrote before the marker (and
    the sweeps remove it) or now sees the marker and is refused.
    """
    for attempt in range(_MARKER_TRIES):
        try:
            table.put_item(Item=item)
            return
        except ClientError as err:
            code = err.response.get("Error", {}).get("Code", "")
            if code not in {"TransactionConflictException", "TransactionConflict"}:
                raise
            if attempt == _MARKER_TRIES - 1:
                raise
            logger.warning(
                "Erasure marker write collided with a transaction; retrying",
                extra={"attempt": attempt + 1, "sk": item.get("SK")},
            )
            time.sleep(min(0.2 * 2**attempt, 3.0) * (0.5 + random.random()))


def _erase(tenant_id: str, time_left: Callable[[], float]) -> tuple[int, int, bool]:
    """Erase the tenant; return ``(rows, objects, complete)``."""
    rows = 0
    # Before the first delete: an indexer whose write finds the tenant's index gone
    # reads this to drop the write quietly while the asset rows still exist.
    marker_table = _table("ASSETS_TABLE_NAME")
    _put_marker(marker_table, keys.tenant_erasing_key(tenant_id))
    # Stays after the marker goes (TTL removes it): a connector event that reaches the
    # storage-root projection after the erasure finished is refused against it.
    _put_marker(
        marker_table,
        {
            **keys.tenant_erased_key(tenant_id),
            "purge_at": int(time.time()) + keys.TENANT_ERASED_TTL_SECONDS,
        },
    )
    # The files first (quick to repeat), then each table in turn.
    objects = 0
    s3 = boto3.client("s3")
    try:
        for bucket, prefix in _owned_prefixes(tenant_id):
            objects += erase_prefix(s3, bucket, prefix, time_left=time_left)
    except ErasureIncomplete:
        return rows, objects, False
    assets = _table("ASSETS_TABLE_NAME")
    swept_key = _swept_key(tenant_id)
    swept = bool(assets.get_item(Key=swept_key, ConsistentRead=True).get("Item"))
    for env_name in _TABLE_ENV:
        if swept and env_name == "ASSETS_TABLE_NAME":
            continue
        result = tenant_erasure.erase_tenant_rows(
            _table(env_name), tenant_id, time_left=time_left, margin_seconds=_MARGIN_SECONDS
        )
        rows += result.total_deleted
        if not result.complete:
            return rows, objects, False
    if not swept:
        assets.put_item(Item=swept_key)
    closing_rows, complete = _closing_pass(tenant_id, time_left)
    return rows + closing_rows, objects, complete


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """SQS batch of EventBridge envelopes; answers ``batchItemFailures``."""

    def time_left() -> float:
        return context.get_remaining_time_in_millis() / 1000

    def handle(envelope: dict[str, Any], body: str) -> None:
        request = tenant_erasure.deletion_request(envelope)
        if request is None:
            _count("TenantErasureSkipped")
            return
        rows, objects, complete = _erase(request.tenant_id, time_left)
        _count("TenantAssetRowsErased", rows)
        _count("TenantAssetFilesErased", objects)
        if not complete:
            # Out of time: positions are saved; the same event continues on a fresh message.
            tenant_erasure.requeue_message(os.environ.get("ERASURE_QUEUE_URL", ""), body)
            _count("TenantErasureContinued")
            return
        logger.info(
            "Erased the assets domain's data for a deleted tenant",
            extra={"tenant_id": request.tenant_id, "rows": rows, "objects": objects},
        )
        tenant_erasure.publish_ack(
            TenantDataErased(
                tenant_id=request.tenant_id,
                items_deleted=rows,
                objects_deleted=objects,
                erasure_contract_version=request.contract_version,
            )
        )

    return tenant_erasure.run_batch(
        event, handle, on_malformed=lambda: _count("MalformedRecordsDropped")
    )
