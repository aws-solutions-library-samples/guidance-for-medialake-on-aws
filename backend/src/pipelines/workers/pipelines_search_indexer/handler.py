"""Pipeline search indexer — syncs DynamoDB Streams to OpenSearch ml-pipelines index.

Processes DynamoDB Streams events from the pipelines table and indexes/deletes
pipeline documents in the ``ml-pipelines`` OpenSearch index. Only processes
records with SK starting with ``PIPELINE#`` (ignores VERSION#, DLQ#).

"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()

INDEX_NAME = "ml-pipelines"
SK_PREFIX = "PIPELINE#"


def _get_os_client() -> Any:
    """Lazy-load the OpenSearch client from the opensearch-client layer."""
    from opensearch_client import get_client

    return get_client()


# Ensure index mappings exist on cold start so fields are never auto-mapped
# as text (which breaks sorting). Idempotent — no-op if indexes already exist.
def _ensure_indexes(client: Any) -> None:
    from infra.search_client import ensure_index_mappings

    ensure_index_mappings(client)


_os_client_singleton: Any = None


def _get_or_create_client() -> Any:
    """Return the cached OpenSearch client, ensuring indexes on first call."""
    global _os_client_singleton
    if _os_client_singleton is None:
        _os_client_singleton = _get_os_client()
        _ensure_indexes(_os_client_singleton)
    return _os_client_singleton


def _deserialize_image(image: dict[str, Any]) -> dict[str, Any]:
    """Convert a DynamoDB JSON image to a plain Python dict."""
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _node_versions_of(nodes: Any) -> list[str]:
    """The distinct ``nodeType@version`` pairs a pipeline pins, sorted.

    Projected so the pipelines list can answer "has any node here got a newer
    version" from the list document alone. The alternative shapes were both worse:
    shipping the whole ``configuration`` makes a list payload enormous, and asking
    per row is one request per pipeline.

    Nodes are plain dicts here (this worker maps the raw DynamoDB image), and the
    canvas and the seeded templates disagree on casing, so both ``node_type`` and
    ``nodeType`` are read. A node missing either half contributes nothing — a
    half-formed reference cannot be compared against a catalog version, and
    guessing would produce a wrong nudge. Sorted and de-duplicated so the document
    is stable across reindexes and two instances of one version read as one.
    """
    if not isinstance(nodes, list):
        return []
    pairs: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_type = node.get("node_type") or node.get("nodeType")
        version = node.get("version")
        if node_type and version:
            pairs.add(f"{node_type}@{version}")
    return sorted(pairs)


def _uses_presets_of(nodes: Any) -> list[str]:
    """The distinct presets a pipeline's nodes came from, as ``presetId@origin``.

    Projected for the same reason ``node_versions`` is: "which pipelines use this
    preset?" is a list-level question, and answering it per row means reading every
    pipeline's ``configuration``.

    Keyed by origin as well as id because a preset id is unique only WITHIN an
    origin — a tenant may hold a copy of ``web-proxy-720p`` beside the system preset
    of that name, and collapsing them would credit one preset's usage to the other.
    A node with an id but no origin is recorded as ``@unknown`` rather than dropped:
    the usage is real, and dropping it would undercount silently.

    Both casings are read for the same reason ``_node_versions_of`` reads both — this
    worker maps the raw DynamoDB image, and the canvas and the seeded templates
    disagree on casing.
    """
    if not isinstance(nodes, list):
        return []
    pairs: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            continue
        preset_id = node.get("source_preset_id") or node.get("sourcePresetId")
        if not preset_id:
            continue
        origin = node.get("source_preset_origin") or node.get("sourcePresetOrigin") or "unknown"
        pairs.add(f"{preset_id}@{origin}")
    return sorted(pairs)


def _trigger_types_of(nodes: Any) -> list[str]:
    """The distinct trigger node types in a pipeline's node list, sorted.

    Matched by ``node_type`` against
    :data:`domain.trigger_provisioner.TRIGGER_NODE_TYPES` **as well as** by
    ``category``, because ``category`` alone is not a reliable answer to "is this
    a trigger?": the canvas serializer defaults it to ``"flow"``
    (``category: n.data.category ?? 'flow'``), so every canvas-authored pipeline
    stores its trigger as ``flow`` while the seeded platform templates hard-code
    ``"trigger"``. Both shapes are live in the same account. This is the same
    predicate the deploy worker uses to find triggers to provision, and matching
    it here is the point — the search projection now agrees with what was
    actually deployed.

    That fixes ``trigger_count`` as a side effect: it counted ``category ==
    "trigger"`` only, so it read 0 for every pipeline built on the canvas.

    A node whose ``category`` says trigger but whose ``node_type`` is unknown is
    still counted, and contributes its raw ``node_type`` — better an unfamiliar
    label than a silently missing trigger. Sorted and de-duplicated so a document
    is stable across reindexes and two triggers of one kind read as one kind.

    Nodes here are plain dicts, not ``NodeConfig``: this worker maps the raw
    DynamoDB image, where ``configuration`` is a JSON string.
    """
    if not isinstance(nodes, list):
        return []

    from domain.trigger_provisioner import TRIGGER_NODE_TYPES  # noqa: PLC0415 — lazy (test-light)

    found: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_type = str(node.get("node_type") or "").strip()
        is_trigger = node_type in TRIGGER_NODE_TYPES or (
            str(node.get("category") or "").strip().lower() == "trigger"
        )
        if is_trigger and node_type:
            found.add(node_type)
    return sorted(found)


def _to_pipeline_document(item: dict[str, Any]) -> dict[str, Any]:
    """Map a deserialized DynamoDB pipeline item to an OpenSearch document.

    The ``configuration`` field is stored as a JSON string in DynamoDB
    (see ``_serialize_configuration`` in ``infra/repositories.py``), so
    we parse it back to a dict here before inspecting ``nodes``. Older
    or malformed rows may contain a dict, a malformed string, or an
    empty value — all are handled defensively.
    """
    raw_configuration = item.get("configuration") or {}
    if isinstance(raw_configuration, str):
        try:
            configuration = json.loads(raw_configuration) if raw_configuration else {}
        except (ValueError, TypeError):
            logger.warning(
                "Failed to parse configuration JSON — treating as empty",
                extra={"pipeline_id": item.get("pipeline_id", "")},
            )
            configuration = {}
    elif isinstance(raw_configuration, dict):
        configuration = raw_configuration
    else:
        configuration = {}

    nodes = configuration.get("nodes") or []
    node_count = len(nodes) if isinstance(nodes, list) else 0
    trigger_types = _trigger_types_of(nodes)
    node_versions = _node_versions_of(nodes)
    uses_presets = _uses_presets_of(nodes)

    return {
        "pipeline_id": item.get("pipeline_id", ""),
        "tenant_id": item.get("tenant_id", ""),
        "name": item.get("name", ""),
        # Name history (owner-side, written in the rename transaction), so a search
        # by a past name still finds the pipeline.
        "previous_names": [str(n) for n in (item.get("previous_names") or []) if n],
        "description": item.get("description", ""),
        "status": item.get("status", ""),
        "active": item.get("active", False),
        "created_by": item.get("created_by"),
        "team_id": item.get("team_id"),
        "project_id": item.get("project_id"),
        "owner_id": item.get("owner_id"),
        # Governance tags — keyword-indexed so the tag filter on
        # the pipeline list and the grant-compiled visibility filters
        # can term-match them. Tenant scoping comes from the
        # mandatory tenant_id term in every query.
        "tags": [str(t) for t in (item.get("tags") or []) if t],
        "node_count": node_count,
        # The nodeType@version pairs this pipeline pins, for the list's
        # node-update-available answer. Degrades to [] on older documents.
        "node_versions": node_versions,
        # The presets this pipeline's nodes came from (preset lineage), so "used by"
        # is answerable from the list index. Recomputed from the image on every write,
        # so it is never partially filled — an emptied list means the pipeline really
        # has no preset provenance.
        "uses_presets": uses_presets,
        # Derived from `trigger_types` rather than counted separately, so the
        # count and the list can never disagree about what a trigger is.
        "trigger_count": len(trigger_types),
        "trigger_types": trigger_types,
        "current_version": item.get("current_version") or 1,
        "source_template_id": item.get("source_template_id"),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
    }


def _extract_pipeline_id(keys: dict[str, Any]) -> str:
    """Extract pipeline_id from DynamoDB Keys (SK = PIPELINE#{id})."""
    sk_raw = keys.get("SK", {})
    sk_value = sk_raw.get("S", "") if isinstance(sk_raw, dict) else str(sk_raw)
    return sk_value.replace("PIPELINE#", "") if sk_value.startswith("PIPELINE#") else sk_value


@tracer.capture_method
def _process_record(record: dict[str, Any], os_client: Any) -> None:
    """Process a single DynamoDB Streams record."""
    event_name = record.get("eventName", "")
    dynamodb_data = record.get("dynamodb", {})
    keys = dynamodb_data.get("Keys", {})

    # Filter: only process PIPELINE# records. Sub-family rows share the
    # prefix (PIPELINE#{id}#VERSION#{n} / PIPELINE#{id}#DRAFT#{draftId}) and
    # must never be indexed as pipelines — drafts in particular are a
    # separate identity space excluded from every default surface.
    sk_raw = keys.get("SK", {})
    sk_value = sk_raw.get("S", "") if isinstance(sk_raw, dict) else str(sk_raw)
    if not sk_value.startswith(SK_PREFIX):
        logger.debug("Skipping non-pipeline record", extra={"sk": sk_value})
        return
    if "#VERSION#" in sk_value or "#DRAFT#" in sk_value:
        logger.debug("Skipping pipeline sub-family record", extra={"sk": sk_value})
        return

    pipeline_id = _extract_pipeline_id(keys)

    if event_name in ("INSERT", "MODIFY"):
        new_image = dynamodb_data.get("NewImage")
        if not new_image:
            logger.warning(
                "No NewImage in INSERT/MODIFY record", extra={"pipeline_id": pipeline_id}
            )
            return

        item = _deserialize_image(new_image)
        doc = _to_pipeline_document(item)
        os_client.index(index=INDEX_NAME, id=pipeline_id, body=doc)
        logger.info("Indexed pipeline", extra={"pipeline_id": pipeline_id, "event": event_name})

    elif event_name == "REMOVE":
        os_client.delete(index=INDEX_NAME, id=pipeline_id, ignore=[404])
        logger.info("Deleted pipeline from index", extra={"pipeline_id": pipeline_id})

    else:
        logger.debug("Ignoring unknown event", extra={"event_name": event_name})


def _reindex_all(os_client: Any) -> dict[str, Any]:
    """Drop + recreate the pipelines index with the correct mapping, then
    re-index every PIPELINE# row from DynamoDB.

    Self-heal for a drifted index (e.g. dynamically mapped after an
    environment rebuild, which silently breaks bare-field term filters and
    keyword sorts). Invoked on demand with ``{"action": "reindex"}`` — never
    on the stream path. Mirrors the executions indexer's reindex.

    Operational constraint (deliberate, matching the executions reindex): the
    rebuild is NOT serialized with live stream writes. A stream event landing
    mid-scan can be overwritten by an older scanned row (stale until the next
    stream event) and a REMOVE can be resurrected by the scan. Run it while
    writes to the table are idle — or disable the stream event source mapping
    for the duration — and expect brief search unavailability during the
    drop/rebuild. Acceptable for its purpose: the target index is already
    broken, and the source of truth (DynamoDB) is never touched.
    """
    import os as _os

    import boto3 as _boto3
    from infra.search_client import _PIPELINES_MAPPING, INDEX_PIPELINES

    # Recreate the index with the explicit mapping (types become immutable once
    # set, so a drifted field can only be fixed by delete + recreate).
    try:
        if os_client.indices.exists(index=INDEX_PIPELINES):
            os_client.indices.delete(index=INDEX_PIPELINES)
            logger.info("Dropped drifted index", extra={"index": INDEX_PIPELINES})
    except Exception:  # noqa: BLE001
        logger.exception("Index delete failed (continuing to create)")
    os_client.indices.create(index=INDEX_PIPELINES, body=_PIPELINES_MAPPING)

    table_name = _os.environ.get("PIPELINES_TABLE") or _os.environ.get("PIPELINES_TABLE_NAME", "")
    table = _boto3.resource("dynamodb").Table(table_name)

    indexed = 0
    scan_kwargs: dict[str, Any] = {}
    while True:
        resp = table.scan(**scan_kwargs)
        for item in resp.get("Items", []):
            sk = str(item.get("SK", ""))
            # Only top-level PIPELINE# rows — same identity rules as the
            # stream path (VERSION#/DRAFT# sub-family rows are never indexed).
            if not sk.startswith(SK_PREFIX) or "#VERSION#" in sk or "#DRAFT#" in sk:
                continue
            doc = _to_pipeline_document(item)
            os_client.index(index=INDEX_PIPELINES, id=sk[len(SK_PREFIX) :], body=doc)
            indexed += 1
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        scan_kwargs["ExclusiveStartKey"] = last

    logger.info("Reindex complete", extra={"index": INDEX_PIPELINES, "indexed": indexed})
    return {"reindexed": indexed}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """DynamoDB Streams event handler — sync pipeline records to OpenSearch.

    Also supports an on-demand ``{"action": "reindex"}`` maintenance invocation
    that rebuilds the index from DynamoDB (drift self-heal).
    """
    if event.get("action") == "reindex":
        return _reindex_all(_get_or_create_client())

    records = event.get("Records", [])
    if not records:
        logger.info("No records to process")
        return

    os_client = _get_or_create_client()
    failed_count = 0

    for record in records:
        try:
            _process_record(record, os_client)
        except Exception:
            failed_count += 1
            keys = record.get("dynamodb", {}).get("Keys", {})
            logger.exception("Failed to process record", extra={"keys": keys})

    if failed_count:
        logger.warning("Some records failed", extra={"failed": failed_count, "total": len(records)})
