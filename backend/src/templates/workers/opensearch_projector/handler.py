"""OpenSearch projector — syncs DynamoDB Streams to the ``ml-templates`` index.

Projects **root** records — those whose ``entity_type`` is a projectable catalog
entity: packages, standalone resources and internal templates — into one
denormalized browse doc per entity (keyed by ``doc_type``). Non-root records
(releases, refs, edges, drafts, versions, latest pointers) are ignored: the read
model is browse-only and rebuildable from DynamoDB + S3. Internal-template
soft-delete (``is_deleted``) removes the doc from browse.

The event source is deliberately unfiltered — see the stack comment on
``_create_projector_worker``. ``entity_type`` is the single gate.

The browse-doc mapping lives in :func:`infra.search_gateway.build_browse_doc`
(re-exported here as ``to_browse_doc``) so the projector and the publish pipeline
produce the read model from one place.

An on-demand ``{"action": "reproject"}`` invocation drops the index and rebuilds
every browse doc from DynamoDB — see :func:`reproject_all`.

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from infra.search_gateway import (
    _PROJECTABLE_ENTITIES,
    TemplatesSearchGateway,
    build_browse_doc,
    doc_id,
)

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()
_gateway_singleton: TemplatesSearchGateway | None = None

# Re-export for callers/tests.
to_browse_doc = build_browse_doc


def _get_gateway() -> TemplatesSearchGateway:
    global _gateway_singleton
    if _gateway_singleton is None:
        gateway = TemplatesSearchGateway()
        # The projector is the writer that would otherwise auto-create the index
        # by indexing into it — and an auto-created (dynamic-mapped) index 400s
        # the first catalog aggregation. Ensured once per cold start, the same
        # pattern the pipelines search indexer uses.
        gateway.ensure_index()
        _gateway_singleton = gateway
    return _gateway_singleton


def _deserialize_image(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


@tracer.capture_method
def _process_record(record: dict[str, Any], gateway: TemplatesSearchGateway) -> None:
    """Project a single DynamoDB Streams record into the read model.

    ``entity_type`` is the only gate. Root records used to be addressable as
    ``SK == "META"``, but the tenant re-key moved the entity discriminator
    into the sort key (``PACKAGE#<id>#META``), where ``META`` is a *suffix* —
    which neither a Lambda event-source filter nor a ``begins_with`` can express.
    Gating on the projectable entity types is the same decision stated once,
    against the fact that actually determines projectability.
    """
    event_name = record.get("eventName", "")
    data = record.get("dynamodb", {})

    if event_name in ("INSERT", "MODIFY"):
        image = data.get("NewImage")
        if not image:
            return
        item = _deserialize_image(image)
        if item.get("entity_type") not in _PROJECTABLE_ENTITIES:
            return
        doc = build_browse_doc(item)
        if doc is None:
            return
        # Internal-template soft-delete removes the entry from browse.
        if item.get("entity_type") == "InternalTemplate" and item.get("is_deleted"):
            gateway.delete(doc_id(doc))
            return
        gateway.upsert(doc)

    elif event_name == "REMOVE":
        image = data.get("OldImage")
        if not image:
            return
        item = _deserialize_image(image)
        if item.get("entity_type") not in _PROJECTABLE_ENTITIES:
            return
        doc = build_browse_doc(item)
        if doc is not None:
            gateway.delete(doc_id(doc))


@tracer.capture_method
def reproject_all(
    gateway: TemplatesSearchGateway, table: Any = None, *, table_name: str | None = None
) -> dict[str, Any]:
    """Drop ``ml-templates`` and rebuild every browse doc from DynamoDB.

    The catalog re-key changed the document id — it derives from the
    partition, so a re-seeded internal template projects to
    ``internal_template:SYSTEM:{id}`` where it once projected to
    ``internal_template:default:{id}``. Streams alone would write the new
    document and leave the old one indexed forever, so the read model is dropped
    and fully rebuilt rather than converged.

    The rebuild is deliberately **not** serialized with live stream writes,
    matching the pipelines search indexer's reindex: a stream event landing
    mid-scan can be overwritten by an older scanned row, and browse is briefly
    unavailable during the drop. Run it while catalog writes are idle. The source
    of truth (DynamoDB) is never touched, so the worst case is another run.

    Invoked on demand with ``{"action": "reproject"}`` — never on the stream path.
    """
    if table is None:
        resolved = table_name or os.environ.get("TEMPLATES_TABLE_NAME", "")
        if not resolved:
            raise RuntimeError(
                "TEMPLATES_TABLE_NAME is not set — a reprojection cannot find the catalog"
            )
        table = boto3.resource("dynamodb").Table(resolved)

    dropped = gateway.drop_index()
    # Recreate with the explicit mapping BEFORE the first upsert — the upsert
    # would otherwise auto-create the index with dynamic (text) mappings, which
    # is precisely the state a reprojection exists to repair.
    gateway.ensure_index()

    projected = 0
    skipped_deleted = 0
    scan_kwargs: dict[str, Any] = {
        "FilterExpression": "entity_type IN (:package, :resource, :internal)",
        "ExpressionAttributeValues": {
            ":package": "Package",
            ":resource": "StandaloneResourceRoot",
            ":internal": "InternalTemplate",
        },
    }
    while True:
        response = table.scan(**scan_kwargs)
        for item in response.get("Items", []):
            # Soft-deleted internal templates are absent from browse — the same
            # rule the stream path applies, stated once per outcome not twice.
            if item.get("entity_type") == "InternalTemplate" and item.get("is_deleted"):
                skipped_deleted += 1
                continue
            doc = build_browse_doc(item)
            if doc is None:
                continue
            gateway.upsert(doc)
            projected += 1
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        scan_kwargs["ExclusiveStartKey"] = last_key

    result = {
        "dropped_existing_index": dropped,
        "projected": projected,
        "skipped_deleted": skipped_deleted,
    }
    logger.info("Reprojection complete", extra=result)
    return result


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> Any:  # noqa: ARG001
    """DynamoDB Streams handler — project template root records to OpenSearch.

    Also supports an on-demand ``{"action": "reproject"}`` maintenance invocation
    that drops the index and rebuilds it from DynamoDB (see
    :func:`reproject_all`).
    """
    if event.get("action") == "reproject":
        return reproject_all(_get_gateway())

    records = event.get("Records", [])
    if not records:
        logger.info("No records to process")
        return None

    gateway = _get_gateway()
    failed = 0
    for record in records:
        try:
            _process_record(record, gateway)
        except Exception:
            failed += 1
            logger.exception(
                "Failed to project record",
                extra={"keys": record.get("dynamodb", {}).get("Keys", {})},
            )
    if failed:
        logger.warning(
            "Some records failed projection", extra={"failed": failed, "total": len(records)}
        )
    return None
