"""Node-preset search indexer — nodes-table DynamoDB Streams → ``nodes-presets``.

Maintains the preset search projection. Only ``PRESET#`` pointer rows are indexed:
``#VERSION#`` children are immutable bodies nobody searches, and ``NODE#`` rows
belong to the ``nodes`` index (owned by the catalog seeder).

WHY A STREAM RATHER THAN INDEXING IN THE ROUTE
---------------------------------------------
Tenant presets are written by the API, so the alternative was indexing inline after
the DynamoDB write. That couples a user's "save as preset" to OpenSearch being up,
and it fails in the worse of the two directions: either the request errors after the
preset was already durably saved, or it succeeds and the preset is invisible in the
library with nothing to indicate why. A stream makes search a RETRIED projection
with DynamoDB as the source of truth — the same shape as
``pipelines_search_indexer`` and ``models_search_indexer``.

Partial batch failure is reported back to the event source, so a record that fails
is retried rather than dropped. Under ``ReportBatchItemFailures`` an unreported
exception would silently discard the whole batch.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()

#: Only preset POINTER rows. ``PRESET#{nodeId}#{presetId}`` is indexed;
#: ``PRESET#{nodeId}#{presetId}#VERSION#{semver}`` is not.
SK_PREFIX = "PRESET#"
_VERSION_MARKER = "#VERSION#"

_gateway: Any = None


def _get_gateway() -> Any:
    """Per-container gateway, converging the index schema on first use."""
    global _gateway
    if _gateway is None:
        from infra.preset_search_gateway import PresetSearchGateway

        _gateway = PresetSearchGateway()
        _gateway.ensure_index()
    return _gateway


def _deserialize_image(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _key_of(keys: dict[str, Any], name: str) -> str:
    raw = keys.get(name, {})
    return raw.get("S", "") if isinstance(raw, dict) else str(raw)


def to_preset_document(item: dict[str, Any], pk: str, sk: str) -> dict[str, Any]:
    """Map a deserialized preset row to its search document.

    Field selection is deliberate rather than a blanket copy: ``configuration`` is
    carried through for ``_source`` (so a hit returns the whole preset) but is
    ``enabled: false`` in the mapping, and nothing else on the row is searchable.

    Defaults mirror the domain model so a document indexed from a row written before
    a field existed still validates when read back as a ``NodePreset`` — an older row
    with no ``deleted`` attribute must read as not-deleted, not as missing.
    """
    from infra.preset_search_mappings import preset_doc_key

    copied_from = item.get("copied_from")

    return {
        "doc_key": preset_doc_key(pk, sk),
        "preset_id": item.get("preset_id", ""),
        "node_id": item.get("node_id", ""),
        "name": item.get("name", ""),
        "description": item.get("description", ""),
        "icon": item.get("icon", ""),
        "origin": item.get("origin", ""),
        "owner_tenant_id": item.get("owner_tenant_id"),
        "tags": [str(t) for t in (item.get("tags") or []) if t],
        "node_version_range": item.get("node_version_range", "*"),
        "target_node_version": item.get("target_node_version", ""),
        "partial": bool(item.get("partial", False)),
        # DynamoDB returns numbers as Decimal; OpenSearch wants a plain int.
        "revision": int(item.get("revision") or 0),
        "latest_version": item.get("latest_version"),
        "deprecated": bool(item.get("deprecated", False)),
        "deleted": bool(item.get("deleted", False)),
        "deleted_at": item.get("deleted_at"),
        "copied_from": copied_from if isinstance(copied_from, dict) else None,
        "created_by": item.get("created_by", ""),
        "created_at": item.get("created_at") or None,
        "updated_at": item.get("updated_at") or None,
        "configuration": item.get("configuration") or {},
        "translations": item.get("translations") or {},
    }


def _is_preset_pointer(sk: str) -> bool:
    """True for a preset pointer row, false for version children and node rows."""
    return sk.startswith(SK_PREFIX) and _VERSION_MARKER not in sk


@tracer.capture_method
def _process_record(record: dict[str, Any], gateway: Any) -> None:
    from infra.preset_search_mappings import preset_doc_key

    event_name = record.get("eventName", "")
    data = record.get("dynamodb", {})
    keys = data.get("Keys", {})
    pk = _key_of(keys, "PK")
    sk = _key_of(keys, "SK")

    if not _is_preset_pointer(sk):
        logger.debug("Skipping non-preset row", extra={"sk": sk})
        return

    doc_key = preset_doc_key(pk, sk)

    if event_name in ("INSERT", "MODIFY"):
        new_image = data.get("NewImage")
        if not new_image:
            logger.warning("No NewImage on INSERT/MODIFY", extra={"doc_key": doc_key})
            return
        item = _deserialize_image(new_image)
        # A soft-deleted preset is STILL indexed, carrying `deleted: true`, rather
        # than removed from the index. The document is what a provenance read
        # resolves to, and every search filters `deleted: false` anyway — so
        # deleting it here would lose the tombstone's only purpose.
        gateway.index_preset(to_preset_document(item, pk, sk))
        logger.info("Indexed preset", extra={"doc_key": doc_key, "event": event_name})

    elif event_name == "REMOVE":
        # Reached only by a TTL expiry or a genuine hard delete — the API soft-deletes.
        gateway.delete_preset(doc_key)
        logger.info("Removed preset from index", extra={"doc_key": doc_key})

    else:
        logger.debug("Ignoring event", extra={"event_name": event_name})


def _reindex_all(gateway: Any) -> dict[str, Any]:
    """Rebuild the preset index from DynamoDB (drift self-heal).

    Invoked on demand with ``{"action": "reindex"}`` — never on the stream path.
    Needed because mapping types are immutable: a field that got dynamic-mapped
    (e.g. by a write that raced an index delete) can only be fixed by drop + rebuild.

    Operational constraint, stated because it is a real one and mirrors the pipelines
    reindex: the rebuild is NOT serialized with live stream writes. A stream event
    landing mid-scan can be overwritten by an older scanned row, and a REMOVE can be
    resurrected. Run it while preset writes are idle, or disable the event source for
    the duration. Search is briefly unavailable during the drop. Acceptable for its
    purpose — the index is already wrong, and DynamoDB is never touched.
    """
    import boto3

    gateway.drop_index()
    gateway.ensure_index()

    table_name = os.environ.get("NODES_TABLE_NAME", "")
    table = boto3.resource("dynamodb").Table(table_name)

    indexed = 0
    scan_kwargs: dict[str, Any] = {}
    while True:
        resp = table.scan(**scan_kwargs)
        for item in resp.get("Items", []):
            sk = str(item.get("SK", ""))
            pk = str(item.get("PK", ""))
            if not _is_preset_pointer(sk):
                continue
            gateway.index_preset(to_preset_document(item, pk, sk))
            indexed += 1
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        scan_kwargs["ExclusiveStartKey"] = last

    logger.info("Preset reindex complete", extra={"indexed": indexed})
    return {"reindexed": indexed}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> Any:  # noqa: ARG001
    """Stream handler, plus an on-demand ``{"action": "reindex"}`` rebuild."""
    if event.get("action") == "reindex":
        return _reindex_all(_get_gateway())

    records = event.get("Records", [])
    if not records:
        logger.info("No records to process")
        return {"batchItemFailures": []}

    gateway = _get_gateway()
    failures: list[dict[str, str]] = []

    for record in records:
        try:
            _process_record(record, gateway)
        except Exception:
            # Reported per record so the event source retries just this one. An
            # unreported exception would fail — and therefore discard — the batch.
            sequence = record.get("dynamodb", {}).get("SequenceNumber", "")
            logger.exception("Failed to index preset record", extra={"sequence": sequence})
            if sequence:
                failures.append({"itemIdentifier": sequence})

    if failures:
        logger.warning(
            "Reporting partial batch failure",
            extra={"failed": len(failures), "total": len(records)},
        )
    return {"batchItemFailures": failures}
