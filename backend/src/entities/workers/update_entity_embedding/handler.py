"""EmbeddingWorker Lambda handler — entity vectors for semantic entity search.

Consumes entity lifecycle events from SQS and keeps one embedding document per
entity in the OpenSearch ``entities-vectors`` k-NN index, which
``GET /entities/search/semantic`` queries.

- ``EntityCreated`` / ``EntityUpdated``: re-read the authoritative DynamoDB row,
  embed its name + description + the type's own ``description`` metadata +
  aliases with Amazon Bedrock Titan Text Embeddings V2, and index the vector. The row is re-read rather than trusting
  the event, so events can arrive in any order and the index still converges on
  the current state. When the stored vector was already built from the same
  text (same ``text_hash``), Bedrock is not called: most updates change fields
  that are not embedded (counts, metadata, lifecycle), and each embedding is a
  paid model call.
- ``EntityMetadataUpdated`` / ``MetadataAliasUpdated`` (entity scope only): the
  same upsert, because the type's own ``description`` (an interview's or a story's
  summary) is part of the embedded text. Another scope is ignored.
- ``EntityDeleted``: delete the vector. Erasure publishes this event too, so an
  erased entity's name-derived vector is removed with it.
- ``EntityMerged``: delete the merged-away entity's vector and re-embed the
  canonical entity, which may have absorbed aliases.

An entity that is soft-deleted, merged away, or has no embeddable text has its
vector removed rather than skipped, so a stale vector never outlives the text it
was built from.

Entry point: handler()

Returns ``batchItemFailures`` for partial batch retry. Transient Bedrock,
DynamoDB and OpenSearch errors are retried by SQS and land in the DLQ after
``maxReceiveCount`` attempts.

"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.repositories import EntityRepository, entity_type_partition_order

from shared_utilities import background_middleware, entity_keys

logger = Logger()
tracer = Tracer()
metrics = Metrics()


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

UPSERT_EVENT_TYPES: frozenset[str] = frozenset({"EntityCreated", "EntityUpdated", "EntityRestored"})
#: ``EntityDeleted`` is the projection-removal trigger. Trashed, Purging and
#: Purged remove the vector too: a trashed entity keeps no embedding, and a purging one
#: must lose it before the purge may finish.
DELETE_EVENT_TYPES: frozenset[str] = frozenset(
    {"EntityDeleted", "EntityTrashed", "EntityPurging", "EntityPurged"}
)
MERGE_EVENT_TYPES: frozenset[str] = frozenset({"EntityMerged"})
#: Metadata writes and alias moves change the type's own ``description``, which is
#: embedded. They name the entity as ``resource_id`` (contracts/events/
#: entity-metadata-updated, metadata-alias-updated) and only the entity scope is ours.
METADATA_EVENT_TYPES: frozenset[str] = frozenset({"EntityMetadataUpdated", "MetadataAliasUpdated"})
SUPPORTED_EVENT_TYPES: frozenset[str] = (
    UPSERT_EVENT_TYPES | DELETE_EVENT_TYPES | MERGE_EVENT_TYPES | METADATA_EVENT_TYPES
)

#: Bedrock Titan Text Embeddings V2. Its output width is selectable (256/512/1024)
#: and must equal the k-NN index's ``dimension``, which is fixed at index creation,
#: so it is requested explicitly instead of relying on the model default.
#: Mirrors ``OpenSearch.ENTITY_EMBEDDING_*`` in ``infra/constants``.
EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v2:0"
EMBEDDING_DIMENSIONS = 1024

#: The k-NN index the vectors live in. Set by the stack; the default is the
#: deployed index name so a missing variable still writes where the reader looks.
VECTORS_INDEX = os.environ.get("ENTITY_VECTORS_INDEX", "entities-vectors-0001")

_MERGED_LIFECYCLE_STATE = "merged"

#: Statuses that are never embedded. Mirrors ``domain.events.projection_state`` (a test
#: pins the two together); restated here so the rule is read against the CORE row this
#: worker fetches itself.
_NOT_EMBEDDED_STATUSES = frozenset({"deleted", "purging"})

#: How many times :func:`_sync_entity` re-embeds when the row changed while it was
#: embedding. Each pass costs one Bedrock call; past this the record is failed so
#: SQS retries it later rather than looping inside one invocation.
_MAX_SYNC_PASSES = 3


# ---------------------------------------------------------------------------
# Lazy-initialized AWS clients
# ---------------------------------------------------------------------------

_dynamodb_resource: Any = None
_bedrock_client: Any = None
_opensearch_client: Any = None
_repository: EntityRepository | None = None

#: Per-INVOCATION memo of ``(tenant_id, slug) → metadata namespace`` (the type catalog
#: row's ``source_schema_id``), cleared at the start of every batch. Not kept across
#: invocations, for the indexer's reason: the row changes on a schema publish.
_NAMESPACE_MEMO: dict[tuple[str, str], str | None] = {}


def _get_dynamodb_table() -> Any:
    """Return a DynamoDB Table resource for the entities table."""
    global _dynamodb_resource  # noqa: PLW0603
    if _dynamodb_resource is None:
        _dynamodb_resource = boto3.resource("dynamodb")
    return _dynamodb_resource.Table(entity_keys.data_table_name())


def _get_bedrock_client() -> Any:
    """Return a cached Bedrock Runtime client."""
    global _bedrock_client  # noqa: PLW0603
    if _bedrock_client is None:
        _bedrock_client = boto3.client("bedrock-runtime")
    return _bedrock_client


def _get_repository() -> EntityRepository:
    """Return the entities domain repository (type catalog and assembled metadata)."""
    global _repository  # noqa: PLW0603
    if _repository is None:
        _repository = EntityRepository()
    return _repository


def _get_opensearch_client() -> Any:
    """Return the SigV4 OpenSearch client from the opensearch-client layer."""
    global _opensearch_client  # noqa: PLW0603
    if _opensearch_client is None:
        from opensearch_client import get_client

        _opensearch_client = get_client()
    return _opensearch_client


# ---------------------------------------------------------------------------
# Domain helpers
# ---------------------------------------------------------------------------


def _validate_event_envelope(body: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Validate the EventBridge envelope and return ``(detail_type, tenant_id, detail)``.

    Raises:
        ValueError: If required fields are missing or invalid.
    """
    detail_type = body.get("detail-type")
    if not detail_type:
        raise ValueError("Missing required field 'detail-type' in event envelope")

    detail = body.get("detail")
    if not isinstance(detail, dict):
        raise ValueError("Missing or invalid 'detail' field in event envelope")

    tenant_id = detail.get("tenant_id")
    if not tenant_id:
        raise ValueError("Missing required field 'tenant_id' in event detail")

    return detail_type, tenant_id, detail


def _required(detail: dict[str, Any], field: str) -> str:
    value = detail.get(field)
    if not value:
        raise ValueError(f"Missing required field '{field}' in event detail")
    return str(value)


def _doc_id(tenant_id: str, entity_id: str) -> str:
    """The vector document id: ``{tenant_id}:{entity_id}``."""
    return f"{tenant_id}:{entity_id}"


def _fetch_entity(tenant_id: str, entity_id: str) -> dict[str, Any] | None:
    """Fetch the entity's ``CORE`` row from its partition in ``entities-data``.

    Strongly consistent: the event that triggered this read was published right
    after the write it announces, and an eventually consistent read can still
    return the row from before that write (the old name, or a not-yet-deleted
    entity).
    """
    response = _get_dynamodb_table().get_item(
        Key={"PK": entity_keys.entity_pk(tenant_id, entity_id), "SK": entity_keys.CORE},
        ConsistentRead=True,
    )
    item = response.get("Item")
    if item is not None and _is_searchable(item):
        item = {**item, "own_type_description": _own_type_description(tenant_id, item)}
    return item


def _type_namespace(tenant_id: str, slug: str) -> str | None:
    """The type's metadata namespace: its catalog row's ``source_schema_id``.

    Resolved exactly as the indexer does (``index_entities/logic._type_row_for``):
    tenant partition first, then SYSTEM. Memoized for this invocation.
    """
    memo_key = (tenant_id, slug)
    if memo_key in _NAMESPACE_MEMO:
        return _NAMESPACE_MEMO[memo_key]
    namespace: str | None = None
    for partition in entity_type_partition_order(tenant_id):
        rows = _get_repository().list_entity_types(partition)
        row = next((r for r in rows if r.get("entity_type_id") == slug), None)
        if row is not None:
            namespace = str(row.get("source_schema_id") or "") or None
            break
    _NAMESPACE_MEMO[memo_key] = namespace
    return namespace


def _own_type_description(tenant_id: str, entity: dict[str, Any]) -> str | None:
    """The type's own ``description`` metadata value, or ``None``.

    An interview's summary and a story's summary live there (``metadata[namespace]
    ["description"]``), not in the CORE ``description``. The metadata is the assembled
    production metadata, read through the repository exactly as the indexer reads it.
    Not best-effort: a catalog or metadata read failure raises, so SQS retries the
    record instead of embedding a vector that silently lacks the summary.
    """
    slug = str(entity.get("entity_type_id") or "")
    entity_id = str(entity.get("entity_id") or "")
    if not slug or not entity_id:
        return None
    namespace = _type_namespace(tenant_id, slug)
    if not namespace:
        return None
    full = _get_repository().get(tenant_id, entity_id)
    values = ((full or {}).get("metadata") or {}).get(namespace)
    description = values.get("description") if isinstance(values, dict) else None
    return description.strip() if isinstance(description, str) and description.strip() else None


def _is_searchable(entity: dict[str, Any]) -> bool:
    """Whether an entity should have a vector: live, and not merged away.

    Trash and ``purging`` are NOT searchable. A purging entity's projections are being
    removed and a late ``EntityUpdated`` must not rebuild its vector; a trashed one keeps
    no embedding. The rule is ``domain.events.projection_state`` (restated, see
    :data:`_NOT_EMBEDDED_STATUSES`), applied to the row read here, not to the event name.
    """
    if entity.get("status") in _NOT_EMBEDDED_STATUSES:
        return False
    merged = entity.get("lifecycle_state") == _MERGED_LIFECYCLE_STATE or entity.get("merged_into")
    return not merged


def _build_embedding_input(entity: dict[str, Any]) -> str:
    """Concatenate name, CORE description, the type's own description and aliases.

    Empty fields are skipped so an entity with only a name still embeds. The own-type
    description is attached by :func:`_fetch_entity` (``own_type_description``); it
    follows the CORE description, and is skipped when it repeats it.
    """
    parts: list[str] = []

    name = entity.get("name")
    if name:
        parts.append(str(name))

    description = entity.get("description")
    if description:
        parts.append(str(description))

    own_description = entity.get("own_type_description")
    if own_description and str(own_description) != str(description or ""):
        parts.append(str(own_description))

    aliases = entity.get("aliases") or []
    if isinstance(aliases, list | tuple | set):
        parts.extend(str(alias) for alias in aliases if alias)

    return " ".join(parts).strip()


def _generate_embedding(text: str) -> list[float]:
    """Embed ``text`` with Titan V2 at :data:`EMBEDDING_DIMENSIONS`, normalized.

    Raises:
        ValueError: If the response is malformed or has the wrong width.
        ClientError | BotoCoreError: On Bedrock API errors (retried via SQS).
    """
    response = _get_bedrock_client().invoke_model(
        modelId=EMBEDDING_MODEL_ID,
        body=json.dumps({"inputText": text, "dimensions": EMBEDDING_DIMENSIONS, "normalize": True}),
        contentType="application/json",
        accept="application/json",
    )
    payload = json.loads(response["body"].read())
    embedding = payload.get("embedding")

    if not isinstance(embedding, list) or not embedding:
        raise ValueError("Bedrock Titan returned an invalid embedding response")

    if len(embedding) != EMBEDDING_DIMENSIONS:
        raise ValueError(
            f"Embedding has {len(embedding)} dimensions; expected {EMBEDDING_DIMENSIONS}"
        )

    return embedding


def text_hash(text: str) -> str:
    """Fingerprint of everything that determines the vector: model, width, input text.

    Stored on the vector document so an update that did not change the embedded
    text can skip the Bedrock call. The model and width are part of it, so changing
    either re-embeds every entity rather than keeping vectors from the old model.
    """
    material = f"{EMBEDDING_MODEL_ID}\n{EMBEDDING_DIMENSIONS}\n{text}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


#: Non-vector fields the document carries for search results. They are not part of
#: ``text_hash``, so an update that changes only these must still reach the index.
_METADATA_FIELDS = ("entity_type_id", "lifecycle_state")


def _vector_metadata(entity: dict[str, Any]) -> dict[str, str]:
    return {field: entity.get(field) or "" for field in _METADATA_FIELDS}


def _stored_vector(tenant_id: str, entity_id: str) -> dict[str, Any] | None:
    """The stored ``text_hash`` and metadata of the entity's vector, or ``None`` if unknown.

    A failed lookup is treated as "unknown" and the entity is re-embedded: skipping
    is only an optimization, and a lookup error must never leave a stale vector.
    """
    try:
        response = _get_opensearch_client().get(
            index=VECTORS_INDEX,
            id=_doc_id(tenant_id, entity_id),
            _source_includes=["text_hash", *_METADATA_FIELDS],
            ignore=[404],
        )
    except Exception as e:  # noqa: BLE001 - see docstring: fall back to embedding
        logger.warning(
            "Could not read the stored vector fingerprint; re-embedding",
            extra={"tenant_id": tenant_id, "entity_id": entity_id, "error": str(e)},
        )
        return None
    if not isinstance(response, dict) or not response.get("found"):
        return None
    source = response.get("_source") or {}
    return source if isinstance(source.get("text_hash"), str) else None


def _index_vector(
    entity: dict[str, Any], tenant_id: str, embedding: list[float], *, fingerprint: str
) -> None:
    """Create or replace the entity's vector document."""
    entity_id = str(entity.get("entity_id") or "")
    _get_opensearch_client().index(
        index=VECTORS_INDEX,
        id=_doc_id(tenant_id, entity_id),
        body={
            "entity_id": entity_id,
            "tenant_id": tenant_id,
            **_vector_metadata(entity),
            "name": entity.get("name") or "",
            "model_id": EMBEDDING_MODEL_ID,
            "text_hash": fingerprint,
            "embedded_at": datetime.now(UTC).isoformat(),
            "embedding": embedding,
        },
    )


def _delete_vector(tenant_id: str, entity_id: str) -> None:
    """Delete the entity's vector document. Idempotent: a missing document is fine."""
    _get_opensearch_client().delete(
        index=VECTORS_INDEX, id=_doc_id(tenant_id, entity_id), ignore=[404]
    )


def _wanted_text(entity: dict[str, Any] | None) -> str | None:
    """The text this entity's vector should be built from, or ``None`` for no vector."""
    if entity is None or not _is_searchable(entity):
        return None
    return _build_embedding_input(entity) or None


def _sync_entity(tenant_id: str, entity_id: str) -> str:
    """Bring one entity's vector in line with its DynamoDB row.

    The queue is standard and consumed concurrently, so another invocation may
    delete, merge away or rename this entity while this one is embedding. Writing
    and then re-reading the row closes that window: if the row no longer wants the
    vector just written, it is removed (or rebuilt from the new text). Without the
    re-check, an ``EntityDeleted`` processed during the Bedrock call — including
    one published by erasure — would be followed by this write and leave a vector
    for an entity that no longer exists.

    Returns:
        What happened: ``"indexed"``, ``"unchanged"`` (the stored vector was built
        from the same text and its metadata is current, so nothing was written),
        ``"metadata_updated"`` (same text; only the type or lifecycle fields were
        rewritten, without a Bedrock call) or ``"removed"``.

    Raises:
        RuntimeError: The row kept changing for :data:`_MAX_SYNC_PASSES` passes; the
            record is failed so SQS retries it.
    """
    entity = _fetch_entity(tenant_id, entity_id)
    for attempt in range(_MAX_SYNC_PASSES):
        text = _wanted_text(entity)
        if text is None:
            if entity is not None and _is_searchable(entity):
                logger.warning(
                    "Entity has no embeddable text (name/description/aliases all empty)",
                    extra={"tenant_id": tenant_id, "entity_id": entity_id},
                )
            _delete_vector(tenant_id, entity_id)
            return "removed"

        fingerprint = text_hash(text)
        # Only on the first pass: a later pass runs because the text just changed.
        stored = _stored_vector(tenant_id, entity_id) if attempt == 0 else None
        if stored is not None and stored.get("text_hash") == fingerprint:
            metadata = _vector_metadata(entity)
            if all(stored.get(k) == v for k, v in metadata.items()):
                return "unchanged"
            # Partial update: no Bedrock call, and no upsert, so a vector deleted
            # concurrently (404) is not recreated by this write.
            _get_opensearch_client().update(
                index=VECTORS_INDEX,
                id=_doc_id(tenant_id, entity_id),
                body={"doc": metadata},
                ignore=[404],
            )
            return "metadata_updated"

        embedding = _generate_embedding(text)
        _index_vector(
            {**entity, "entity_id": entity_id}, tenant_id, embedding, fingerprint=fingerprint
        )

        entity = _fetch_entity(tenant_id, entity_id)
        if _wanted_text(entity) == text:
            return "indexed"
        logger.info(
            "Entity changed while embedding; re-syncing its vector",
            extra={"tenant_id": tenant_id, "entity_id": entity_id},
        )

    raise RuntimeError(
        f"Entity {entity_id} kept changing during embedding; leaving it for SQS retry"
    )


# ---------------------------------------------------------------------------
# Per-record processing
# ---------------------------------------------------------------------------


@tracer.capture_method
def _process_record(record: dict[str, Any]) -> None:
    """Process one SQS record carrying an EventBridge envelope.

    Raises:
        json.JSONDecodeError | ValueError: For malformed events.
        Exception: Bedrock, DynamoDB or OpenSearch errors (retried via SQS).
    """
    body = json.loads(record.get("body", ""))
    detail_type, tenant_id, detail = _validate_event_envelope(body)

    if detail_type not in SUPPORTED_EVENT_TYPES:
        logger.warning("Skipping unsupported event type", extra={"detail_type": detail_type})
        return

    if detail_type in MERGE_EVENT_TYPES:
        merged_id = _required(detail, "merged_entity_id")
        canonical_id = _required(detail, "canonical_entity_id")
        _delete_vector(tenant_id, merged_id)
        outcome = _sync_entity(tenant_id, canonical_id)
        logger.info(
            "Applied entity merge to vectors",
            extra={
                "tenant_id": tenant_id,
                "merged_entity_id": merged_id,
                "canonical_entity_id": canonical_id,
                "canonical_outcome": outcome,
            },
        )
        return

    if detail_type in METADATA_EVENT_TYPES:
        if (detail.get("scope") or "entity") != "entity":
            logger.debug(
                "Skipping non-entity metadata event",
                extra={"detail_type": detail_type, "scope": detail.get("scope")},
            )
            return
        entity_id = str(detail.get("entity_id") or detail.get("resource_id") or "")
        if not entity_id:
            raise ValueError("Missing required field 'entity_id' or 'resource_id' in event detail")
    else:
        entity_id = _required(detail, "entity_id")
    if detail_type in DELETE_EVENT_TYPES:
        _delete_vector(tenant_id, entity_id)
        outcome = "removed"
    else:
        outcome = _sync_entity(tenant_id, entity_id)

    logger.info(
        "Synced entity vector",
        extra={
            "detail_type": detail_type,
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "outcome": outcome,
        },
    )


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch handler for entity embedding events."""
    _NAMESPACE_MEMO.clear()
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []
    processed_count = 0

    for record in records:
        message_id = record.get("messageId", "")
        try:
            _process_record(record)
            processed_count += 1
        except (json.JSONDecodeError, ValueError) as e:
            logger.error(
                "Invalid event structure or embedding response",
                extra={
                    "message_id": message_id,
                    "error": str(e),
                    "body_preview": record.get("body", "")[:200],
                },
            )
            batch_item_failures.append({"itemIdentifier": message_id})
        except Exception as e:  # noqa: BLE001 - every failure is retried via SQS
            logger.exception(
                "Error processing entity embedding event",
                extra={"message_id": message_id, "error": str(e)},
            )
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(name="EmbeddingsProcessed", unit=MetricUnit.Count, value=processed_count)
    metrics.add_metric(
        name="EmbeddingsFailed", unit=MetricUnit.Count, value=len(batch_item_failures)
    )
    logger.info(
        "Embedding worker batch processing complete",
        extra={
            "total_records": len(records),
            "processed": processed_count,
            "failures": len(batch_item_failures),
        },
    )
    return {"batchItemFailures": batch_item_failures}
