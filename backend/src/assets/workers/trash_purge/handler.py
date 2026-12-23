"""Trash Purge Worker — DynamoDB Streams consumer(TTL + Streams).

When a trashed asset's ``META#CORE`` row expires via the ``purge_at`` TTL, DynamoDB
emits a REMOVE stream record. This worker reacts by hard-deleting the remaining
asset tree rows (REP#/COMP#/LOC#/EDITION#/REL#/HOLD#, the REPHIST, EMB and REPSTATE partitions,
the segment lanes) and emitting AssetPermanentlyDeleted — no scan, no GSI.

Most of what a purge removes does not live in the asset's partition: its derived files
sit in the derived bucket, and its identity pointers (``LOCPTR``) and content claims
(``HASHCLAIM``) sit in partitions of their own, named only by the partition's rows. So
the worker, in order: (1) reads the whole partition, version snapshots included;
(2) deletes the files its locations and version snapshots recorded, only in the derived
bucket and only under ``tenant/{t}/assets/{a}/``; (3) releases the pointers and claims
that still name the asset; (4) deletes the rows; (5) publishes the event, failing the
record if EventBridge does not accept it. Everything outside the partition goes while
the partition still names it, so a retry can always redo the purge.

Interim (Unit D of the assets redesign): the TTL still lives on the core row, but every
lifecycle command now derives it in the same conditional write
(``domain.lifecycle.purge_at_for``): it is set only for an unheld ``trashed`` asset whose
``purge_after`` has been scheduled. The worker re-checks the expired image anyway, as
defence in depth: it purges only a REMOVE made by the TTL service of a core whose state
was ``trashed`` with no holds. Unit G moves the TTL to a revisioned purge marker row.

It also deletes the files of a removed representation. ``POST .../representations/{rep}/remove``
deletes the rows, records ``RepresentationRemoved`` and writes a removal record with the file
list (``REPREMOVED#<rep>#<rev>``) in the same transaction; the outbox publishes the event, a
rule puts it on this worker's SQS queue, and the worker deletes the files that record lists. One role deletes derived files, so the derived bucket exempts one role.
"""

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from domain.events import AssetPermanentlyDeleted
from domain.lifecycle import LifecycleState, holds_of, state_of
from domain.original_location import is_external
from infra.lane_maintenance import enqueue_purge_sweep
from infra.lane_repository import LaneRepository
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_lanes = LaneRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_deserializer = TypeDeserializer()
_s3 = None

#: ``DeleteObjects`` accepts at most this many keys per call.
_DELETE_BATCH = 1000
#: How many per-key S3 errors a failure message quotes; the rest are only counted.
_ERRORS_QUOTED = 5
#: A location row carries the provider its ``LOCPTR`` was keyed under; the registration
#: model's default stands in for a row that predates the field.
_DEFAULT_PROVIDER = "s3"


class DerivedFilesNotDeleted(RuntimeError):
    """``DeleteObjects`` answered 200 but refused some keys.

    S3 reports per-key failures (AccessDenied, throttling) in the response body rather
    than as an error, so they have to be raised by hand: treating the 200 as success
    would delete the rows that name files still in the bucket, and nothing could find
    those files again.
    """


class RemovalNotTrusted(RuntimeError):
    """A ``RepresentationRemoved`` message the worker will not act on.

    The representation still exists, or a recorded prefix reaches past one
    representation's files. Raising makes SQS redeliver and then dead-letter it, and the
    dead-letter queue alarms, so a forged or bad message is seen rather than dropped.
    """


class PurgeEventNotDelivered(RuntimeError):
    """``AssetPermanentlyDeleted`` was not accepted by EventBridge.

    ``publish_event`` reports a failure by returning ``None`` rather than raising,
    which suits a request path but not this worker: search, the entity graph,
    collections and reviews only learn of the purge from this event. Raising turns a
    lost event into a stream retry; by then the purge itself is done, so the retry
    finds nothing left to delete and only publishes again.
    """


def _deserialize(image: dict[str, Any]) -> dict[str, Any]:
    """Convert a DynamoDB-typed stream image into a plain dict."""
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _s3_client():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def _derived_bucket() -> str:
    """The derived bucket's name — the only bucket a purge ever deletes from.

    Refuses rather than proceeding without it: with no bucket to match, every derived
    file would look foreign, the purge would delete the rows anyway, and the files
    would be orphaned exactly as they were before this worker cleaned them up.
    """
    bucket = os.environ.get("DERIVED_BUCKET_NAME", "")
    if not bucket:
        raise RuntimeError("DERIVED_BUCKET_NAME is not configured; refusing to purge")
    return bucket


def _asset_key_prefix(tenant_id: str, asset_id: str) -> str:
    """The derived-bucket namespace a purged asset owns: ``tenant/{t}/assets/{a}/``.

    Only keys under it are ever deleted, whatever the rows say, so a location naming
    another asset's file, a connector's object or an upload never gets it deleted.
    An id containing ``/`` would make the prefix reach into another asset's namespace,
    so one is refused outright.
    """
    if "/" in tenant_id or "/" in asset_id:
        raise ValueError(f"refusing to purge an id containing '/': {tenant_id}/{asset_id}")
    return f"tenant/{tenant_id}/assets/{asset_id}/"


def _split_s3_uri(uri: Any) -> tuple[str, str] | None:
    """``s3://bucket/key`` → ``(bucket, key)``; anything else → ``None``."""
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        return None
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        return None
    return bucket, key


def _recorded_locations(rows: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Every ``(provider, uri)`` the asset recorded, current and historical.

    A location row names where a component's bytes are NOW. A re-render writes its
    bytes at a new uri and prunes the old row, so a prior render is named only by the
    version snapshot taken before it was replaced (``component_locations``). Both are
    read: a file only a snapshot still names is still the asset's file.
    """
    found: set[tuple[str, str]] = set()
    for row in rows:
        entity_type = row.get("entity_type")
        if is_external(row):
            # An Original names the source system's object: no file of Media Lake's and
            # no location pointer. Its row goes with the partition.
            continue
        if entity_type == "location":
            entries = [row]
        elif entity_type == "version":
            entries = row.get("component_locations") or []
        else:
            continue
        for entry in entries:
            uri = entry.get("uri")
            if isinstance(uri, str) and uri:
                found.add((entry.get("provider") or _DEFAULT_PROVIDER, uri))
    return found


def _owned_derived_targets(
    locations: set[tuple[str, str]], *, bucket: str, key_prefix: str
) -> tuple[set[str], set[str]]:
    """Split the recorded uris the asset owns in the derived bucket into keys and prefixes.

    Ownership is decided by where a uri points, never by the location's ``origin``:
    that field is supplied by whoever registered the location, so it cannot be what
    stands between a purge and a connector's object. A uri ending in ``/`` names a
    prefix rather than an object — a frame sequence registers its frames that way,
    as a descriptor, because enumerating thousands of frames as locations would bury
    the asset tree.
    """
    object_keys: set[str] = set()
    prefixes: set[str] = set()
    for _provider, uri in locations:
        parsed = _split_s3_uri(uri)
        if parsed is None:
            continue
        uri_bucket, key = parsed
        if uri_bucket != bucket or not key.startswith(key_prefix):
            continue
        (prefixes if key.endswith("/") else object_keys).add(key)
    return object_keys, prefixes


def _keys_under(bucket: str, prefixes: set[str]) -> set[str]:
    """List the objects under recorded prefixes.

    The recorded prefix is listed as given rather than rebuilt from ids, for the same
    reason exact keys are taken from the rows: the representation segment of a key need
    not be the catalog's representation id.
    """
    found: set[str] = set()
    paginator = _s3_client().get_paginator("list_objects_v2")
    for prefix in sorted(prefixes):
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents") or []:
                found.add(obj["Key"])
    return found


def _delete_objects(bucket: str, object_keys: set[str]) -> int:
    """Delete keys in ``DeleteObjects`` chunks; raise if S3 refused any of them.

    Idempotent: in an unversioned bucket deleting an absent key succeeds, so a retry
    that deletes the same keys again is harmless.
    """
    ordered = sorted(object_keys)
    if not ordered:
        return 0
    client = _s3_client()
    for start in range(0, len(ordered), _DELETE_BATCH):
        chunk = ordered[start : start + _DELETE_BATCH]
        resp = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in chunk], "Quiet": True},
        )
        errors = resp.get("Errors") or []
        if errors:
            quoted = [
                f"{err.get('Key')}: {err.get('Code')} {err.get('Message', '')}".strip()
                for err in errors[:_ERRORS_QUOTED]
            ]
            raise DerivedFilesNotDeleted(
                f"S3 refused {len(errors)} of {len(chunk)} keys in {bucket}: {quoted}"
            )
    return len(ordered)


def _content_claims(
    rows: list[dict[str, Any]], released_pointers: list[dict[str, Any]]
) -> set[tuple[str, str]]:
    """The ``(connector_id, content_hash)`` claims the asset may still hold.

    A claim is minted once, beside the mint's pointer, for the minted component's
    connector and hash. A later version moves the representation's hash but leaves the
    claim on the old one, so each component's whole hash history is paired with its
    connectors: its own hash, its locations' hashes, every snapshot of it, the
    representation's hash and every version of that, and whatever the released
    pointers recorded. Pairing per component keeps the number of conditional deletes
    proportional to the asset rather than to every hash times every connector.
    """
    connectors: dict[tuple[Any, Any], set[str]] = {}
    hashes: dict[tuple[Any, Any], set[str]] = {}
    rep_hashes: dict[Any, set[str]] = {}

    def _note(key: tuple[Any, Any], connector_id: Any, content_hash: Any) -> None:
        if isinstance(connector_id, str) and connector_id:
            connectors.setdefault(key, set()).add(connector_id)
        if isinstance(content_hash, str) and content_hash:
            hashes.setdefault(key, set()).add(content_hash)

    for row in rows:
        entity_type = row.get("entity_type")
        rep_id = row.get("representation_id")
        if entity_type in ("component", "location"):
            _note(
                (rep_id, row.get("component_id")), row.get("connector_id"), row.get("content_hash")
            )
        elif entity_type in ("representation", "version"):
            content_hash = row.get("content_hash")
            if isinstance(content_hash, str) and content_hash:
                rep_hashes.setdefault(rep_id, set()).add(content_hash)
            if entity_type == "version":
                for entry in row.get("component_locations") or []:
                    _note((rep_id, entry.get("component_id")), None, entry.get("content_hash"))
    for pointer in released_pointers:
        _note(
            (pointer.get("representation_id"), pointer.get("component_id")),
            pointer.get("connector_id"),
            pointer.get("content_hash"),
        )

    claims: set[tuple[str, str]] = set()
    for key, connector_ids in connectors.items():
        history = hashes.get(key, set()) | rep_hashes.get(key[0], set())
        claims.update((connector_id, h) for connector_id in connector_ids for h in history)
    return claims


def _remove_outside_partition(tenant_id: str, asset_id: str) -> dict[str, int]:
    """Steps 1–3 of the module doc: what the asset owns that only its rows can name.

    Kept apart from the row delete so the partition read is released before
    ``permanently_delete`` reads it again: segment rows can number in the thousands
    on one asset, and holding two copies of them is what would exhaust memory.
    """
    bucket = _derived_bucket()
    key_prefix = _asset_key_prefix(tenant_id, asset_id)

    rows = _repository.read_asset_partition(tenant_id, asset_id)
    locations = _recorded_locations(rows)
    # A removal record whose message never ran still lists its files: they go with the asset.
    removed = {
        (_DEFAULT_PROVIDER, f)
        for row in rows
        if row.get("entity_type") == "representation_removal"
        for f in row.get("managed_files") or []
        if isinstance(f, str) and f
    }

    object_keys, prefixes = _owned_derived_targets(
        locations | removed, bucket=bucket, key_prefix=key_prefix
    )
    if prefixes:
        object_keys |= _keys_under(bucket, prefixes)
    files_deleted = _delete_objects(bucket, object_keys)

    pointers = _repository.release_location_pointers(tenant_id, asset_id, locations)
    claims_released = _repository.release_content_claims(
        tenant_id, asset_id, _content_claims(rows, pointers)
    )
    return {
        "files_deleted": files_deleted,
        "pointers_released": len(pointers),
        "claims_released": claims_released,
    }


@tracer.capture_method
def _purge_from_record(record: dict[str, Any]) -> bool:
    """Purge an asset tree when its trashed core row was TTL-expired. Returns True if purged."""
    if record.get("eventName") != "REMOVE":
        return False

    old_image = record.get("dynamodb", {}).get("OldImage")
    if not old_image:
        return False

    # Only the TTL service's own deletes. A transactional delete by application code
    # (purge itself, a future cleanup) is not an expiry and must never cascade.
    identity = record.get("userIdentity") or {}
    if identity.get("type") != "Service" or identity.get("principalId") != "dynamodb.amazonaws.com":
        return False

    item = _deserialize(old_image)
    # Only the asset-core row of an unheld trashed asset (TTL expiry of purge_at).
    if item.get("entity_type") != "asset_core":
        return False
    if state_of(item) is not LifecycleState.TRASHED or holds_of(item):
        logger.warning(
            "TTL expired a core that is not an unheld trashed asset; not purging",
            extra={"asset_id": item.get("asset_id"), "status": item.get("status")},
        )
        metrics.add_metric(name="PurgeRefused", unit=MetricUnit.Count, value=1)
        return False

    tenant_id = item.get("tenant_id", "")
    asset_id = item.get("asset_id", "")
    if not tenant_id or not asset_id:
        return False

    # The lane directory goes with the asset partition, so the lanes are named now for
    # the second sweep 15 minutes on: a chunk a straggling writer put back
    # between the purge mark and the delete is caught then.
    namespaces = [
        str(lane.get("namespace") or "")
        for lane in _lanes.list_lanes(tenant_id, asset_id)
        if lane.get("namespace")
    ]
    # Files, pointers and claims first, while the partition still names them: a failure
    # here leaves every row in place for the stream retry to read again.
    counts = _remove_outside_partition(tenant_id, asset_id)
    rows_purged = _repository.permanently_delete(tenant_id, asset_id)
    enqueue_purge_sweep(tenant_id, asset_id, namespaces)

    event_id = publish_event(
        AssetPermanentlyDeleted(
            asset_id=asset_id,
            tenant_id=tenant_id,
            purge_type="automatic",
            rows_purged=rows_purged,
            # From the expired core: the rows are gone once this is published.
            connector_id=str(item.get("connector_id") or ""),
            connector_type=str(item.get("connector_type") or ""),
            source_asset_id=str(item.get("source_asset_id") or ""),
        )
    )
    if event_id is None:
        raise PurgeEventNotDelivered(f"AssetPermanentlyDeleted for {asset_id} was not delivered")
    logger.info(
        "Asset permanently deleted (TTL purge)",
        extra={"asset_id": asset_id, "tenant_id": tenant_id, "rows_purged": rows_purged, **counts},
    )
    return True


@tracer.capture_method
def _delete_removed_representation_files(detail: dict[str, Any]) -> int:
    """Delete the files a committed remove recorded (``RepresentationRemoved``).

    The message only says where to look; it is not proof and nothing in it chooses a file.
    The transaction that commits a remove writes a removal record (``REPREMOVED#<rep>#<rev>``,
    the asset rev that remove committed) with the final file list; the message's ``rev``
    names which record. The worker reads that record (consistent read) and deletes
    only its files, with the same rules as a purge: only the derived bucket, only under
    ``tenant/{t}/assets/{a}/``, a recorded prefix is listed as given, and any key the
    asset's remaining rows still name is kept. Then it deletes the record.

    * No record: the remove never committed (a forged id) or the record is done (a second
      delivery). Nothing is deleted and nothing is raised.
    * The representation still exists: a forged or replayed message. Raises, so SQS
      dead-letters it and the alarm fires.
    * A refused delete raises and keeps the record, so the redelivery retries it.
    """
    tenant_id = str(detail.get("tenant_id") or "")
    asset_id = str(detail.get("asset_id") or "")
    rep_id = str(detail.get("representation_id") or "")
    rev = detail.get("rev")
    if not tenant_id or not asset_id or not rep_id:
        raise RemovalNotTrusted("RepresentationRemoved names no tenant, asset or representation")
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
        raise RemovalNotTrusted(f"RepresentationRemoved carries no usable rev: {rev!r}")
    if _repository.get_representation(tenant_id, asset_id, rep_id) is not None:
        raise RemovalNotTrusted(
            f"representation {rep_id} of asset {asset_id} still exists; deleting nothing"
        )
    # One record per committed remove, keyed by the rev that remove committed: the message
    # only picks among real records, and a second remove of the same id has its own.
    record = _repository.get_representation_removal(tenant_id, asset_id, rep_id, rev)
    if record is None:
        logger.info(
            "No removal record; nothing to delete",
            extra={"tenant_id": tenant_id, "asset_id": asset_id, "representation_id": rep_id},
        )
        return 0
    files = [f for f in record.get("managed_files") or [] if isinstance(f, str) and f]
    bucket = _derived_bucket()
    key_prefix = _asset_key_prefix(tenant_id, asset_id)
    # A recorded prefix lists every key under it. One at or above the asset's
    # representations/ folder would reach files no removed row named.
    reps_folder = f"{key_prefix}representations/"
    too_wide = sorted(
        key
        for key in (k for _, k in filter(None, (_split_s3_uri(f) for f in files)))
        if key.endswith("/") and reps_folder.startswith(key)
    )
    if too_wide:
        raise RemovalNotTrusted(
            f"refusing a prefix that reaches past one representation: {too_wide}"
        )
    object_keys, prefixes = _owned_derived_targets(
        {(_DEFAULT_PROVIDER, f) for f in files}, bucket=bucket, key_prefix=key_prefix
    )
    if prefixes:
        object_keys |= _keys_under(bucket, prefixes)
    live = _recorded_locations(_repository.read_asset_partition(tenant_id, asset_id))
    live_keys, live_prefixes = _owned_derived_targets(live, bucket=bucket, key_prefix=key_prefix)
    kept = {k for k in object_keys if k in live_keys or any(k.startswith(p) for p in live_prefixes)}
    deleted = _delete_objects(bucket, object_keys - kept)
    _repository.delete_representation_removal(tenant_id, asset_id, rep_id, rev)
    logger.info(
        "Removed representation files deleted",
        extra={
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "representation_id": rep_id,
            "files_deleted": deleted,
            "files_still_referenced": len(kept),
        },
    )
    return deleted


def _sqs_detail(record: dict[str, Any]) -> dict[str, Any]:
    """The EventBridge ``detail`` an SQS record carries (the rule delivers the whole event)."""
    body = json.loads(record.get("body") or "{}")
    detail = body.get("detail") if isinstance(body, dict) else None
    if body.get("detail-type") != "RepresentationRemoved" or not isinstance(detail, dict):
        raise ValueError(f"unexpected message on the representation file queue: {body!r:.200}")
    return detail


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Purge expired trashed assets (stream records); delete removed representations' files
    (SQS records of ``RepresentationRemoved``)."""
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    purged = 0

    for record in records:
        if record.get("eventSource") == "aws:sqs":
            message_id = record.get("messageId", "")
            try:
                _delete_removed_representation_files(_sqs_detail(record))
            except Exception:
                logger.exception(
                    "Failed to delete a removed representation's files",
                    extra={"message_id": message_id},
                )
                batch_item_failures.append({"itemIdentifier": message_id})
            continue
        sequence = record.get("dynamodb", {}).get("SequenceNumber", "")
        try:
            if _purge_from_record(record):
                purged += 1
        except Exception:
            logger.exception(
                "Failed to purge asset from stream record", extra={"sequence": sequence}
            )
            if sequence:
                batch_item_failures.append({"itemIdentifier": sequence})

    metrics.add_metric(name="AssetsPurged", unit=MetricUnit.Count, value=purged)
    logger.info(
        "Trash purge batch complete", extra={"purged": purged, "failures": len(batch_item_failures)}
    )
    return {"batchItemFailures": batch_item_failures}
