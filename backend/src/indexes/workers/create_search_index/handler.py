"""Create Search Index Worker — provisions physical indexes asynchronously.

Triggered by ``SearchIndexCreateRequested`` EventBridge events. Reads the
pending SEARCH_INDEX record from DynamoDB, transitions status to ``creating``,
provisions the physical index on the appropriate backend (OpenSearch or
S3 Vectors), and updates the record to ``active`` on success or ``failed``
on error.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_config_table_name = os.environ.get("CONFIG_TABLE_NAME", "")
_s3v_bucket_name = os.environ.get("S3_VECTOR_BUCKET_NAME", "")
_event_bus_name = os.environ.get("EVENT_BUS_NAME", "")


# Lazy-initialised clients
_dynamodb = None
_s3v_client = None


def _get_table():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb").Table(_config_table_name)
    return _dynamodb


def _get_s3v_client():
    global _s3v_client
    if _s3v_client is None:
        _s3v_client = boto3.client("s3vectors")
    return _s3v_client


def _get_opensearch_client():
    """Lazy-load the OpenSearch client from the opensearch-client layer."""
    from opensearch_client import get_client

    return get_client()


# ---------------------------------------------------------------------------
# Domain event dataclasses (inline to avoid cross-package imports at runtime)
# ---------------------------------------------------------------------------


@dataclass
class _SearchIndexCreated:
    tenant_id: str = ""
    index_id: str = ""
    index_type: str = ""
    storage_backend: str = ""
    physical_index_name: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexCreated", init=False)


@dataclass
class _SearchIndexFailed:
    tenant_id: str = ""
    index_id: str = ""
    index_type: str = ""
    storage_backend: str = ""
    error_message: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexFailed", init=False)


# ---------------------------------------------------------------------------
# DynamoDB helpers
# ---------------------------------------------------------------------------

_PK_SUFFIX = "SYSTEM_SETTINGS"
_SK_PREFIX = "SEARCH_INDEX#"


def _pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#{_PK_SUFFIX}"


def _sk(index_id: str) -> str:
    return f"{_SK_PREFIX}{index_id}"


def _gsi1sk(status: str, index_id: str) -> str:
    return f"STATUS#{status}#{index_id}"


def _read_index(tenant_id: str, index_id: str) -> dict[str, Any] | None:
    resp = _get_table().get_item(Key={"PK": _pk(tenant_id), "SK": _sk(index_id)})
    return resp.get("Item")


def _update_status(
    tenant_id: str,
    index_id: str,
    new_status: str,
    expected_version: int,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Transition status with optimistic concurrency and GSI1SK rebuild."""
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    parts = ["#st = :ns", "#updated_at = :ua", "#ver = #ver + :one", "#gsi1sk = :gsi1sk"]
    names: dict[str, str] = {
        "#st": "status",
        "#updated_at": "updated_at",
        "#ver": "version",
        "#gsi1sk": "GSI1SK",
    }
    values: dict[str, Any] = {
        ":ns": new_status,
        ":ua": now,
        ":one": 1,
        ":ev": expected_version,
        ":gsi1sk": _gsi1sk(new_status, index_id),
    }
    if extra:
        for k, v in extra.items():
            parts.append(f"#{k} = :{k}")
            names[f"#{k}"] = k
            values[f":{k}"] = v

    resp = _get_table().update_item(
        Key={"PK": _pk(tenant_id), "SK": _sk(index_id)},
        UpdateExpression="SET " + ", ".join(parts),
        ConditionExpression="attribute_exists(PK) AND #ver = :ev",
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    return resp["Attributes"]


# ---------------------------------------------------------------------------
# Physical index provisioning
# ---------------------------------------------------------------------------


def _generate_physical_name(tenant_id: str, index_type: str, index_id: str) -> str:
    """Generate physical name: ``{tenantId}-{indexType}-{indexIdPrefix}``."""
    prefix = index_id[:18]  # e.g. "sidx-550e8400-e29b"
    return f"{tenant_id}-{index_type}-{prefix}"


@tracer.capture_method
def _create_opensearch_keyword(physical_name: str, record: dict[str, Any]) -> None:
    """Create an OpenSearch keyword index with mapping from schema fields."""
    keyword_config = record.get("keyword_config", {}) or {}
    schema_id = keyword_config.get("schemaId", "")

    # Build mapping properties from schema fields if available
    # For now, create a basic text mapping from any field mappings the config carries.
    properties: dict[str, Any] = {}

    # If field mappings are already provided in the config, use them
    field_mappings = keyword_config.get("fieldMappings", {})
    properties = field_mappings or {}

    body: dict[str, Any] = {
        "settings": {"number_of_shards": 1, "number_of_replicas": 1},
        "mappings": {"properties": properties},
    }

    logger.info(
        "Creating OpenSearch keyword index",
        extra={"physical_name": physical_name, "schema_id": schema_id},
    )
    client = _get_opensearch_client()
    client.indices.create(index=physical_name, body=body)


@tracer.capture_method
def _create_opensearch_vector(physical_name: str, record: dict[str, Any]) -> None:
    """Create an OpenSearch KNN vector index with HNSW parameters."""
    vector_config = record.get("vector_config", {}) or {}
    dimensions = vector_config.get("dimensions", 1024)
    similarity_metric = vector_config.get("similarityMetric", "l2")

    # Map our metric names to OpenSearch KNN space types
    space_type_map = {"l2": "l2", "cosine": "cosinesimil", "euclidean": "l2"}
    space_type = space_type_map.get(similarity_metric, "l2")

    # HNSW parameters (sensible defaults)
    hnsw_config = vector_config.get("hnswConfig", {}) or {}
    ef_construction = hnsw_config.get("efConstruction", 256)
    m = hnsw_config.get("m", 16)
    ef_search = hnsw_config.get("efSearch", 512)

    body: dict[str, Any] = {
        "settings": {
            "index": {
                "knn": True,
                "knn.algo_param.ef_search": ef_search,
            },
            "number_of_shards": 1,
            "number_of_replicas": 1,
        },
        "mappings": {
            "properties": {
                "embedding": {
                    "type": "knn_vector",
                    "dimension": dimensions,
                    "method": {
                        "name": "hnsw",
                        "space_type": space_type,
                        "engine": "faiss",
                        "parameters": {
                            "ef_construction": ef_construction,
                            "m": m,
                        },
                    },
                },
                # Declared explicitly, NOT left to dynamic mapping. A string
                # field OpenSearch maps dynamically becomes `text`, which is
                # analyzed — and the vector plane deletes an asset's vectors with
                # a `term` query on `asset_id` (see infra/vector_store.py). A
                # `term` against an analyzed field matches none of its tokens, so
                # the delete would report `deleted: 0` with no error and stale
                # vectors would survive every re-embed.
                "asset_id": {"type": "keyword"},
                "representation_id": {"type": "keyword"},
                "modality": {"type": "keyword"},
                "embedding_option": {"type": "keyword"},
                "model_id": {"type": "keyword"},
                "model_version": {"type": "keyword"},
                # Clip bounds are filtered as ranges, so they must be numeric.
                "start_ms": {"type": "long"},
                "end_ms": {"type": "long"},
                # The vector channel's pre-filter surface. These
                # filter BEFORE retrieval: KNN returns a fixed top-K, so
                # dropping a trashed or superseded row afterwards shrinks the
                # page rather than deepening it, and a page can come back empty
                # while matching rows sit further down the neighbour list.
                #
                # `is_latest_version` is `boolean` and not a keyword string: a
                # dynamically mapped `"true"` and a real `true` are different
                # values a single `term` filter cannot both match, so one
                # producer writing the string form would silently match nothing.
                "status": {"type": "keyword"},
                "is_latest_version": {"type": "boolean"},
                # Attribution. Fusion joins on the interval, but a hit that
                # cannot name its own row cannot be drilled into or deduplicated.
                "segment_id": {"type": "keyword"},
            },
        },
    }

    logger.info(
        "Creating OpenSearch KNN vector index",
        extra={
            "physical_name": physical_name,
            "dimensions": dimensions,
            "space_type": space_type,
        },
    )
    client = _get_opensearch_client()
    client.indices.create(index=physical_name, body=body)


@tracer.capture_method
def _create_s3_vector(physical_name: str, record: dict[str, Any]) -> None:
    """Create an S3 Vector Index via the S3 Vectors API."""
    vector_config = record.get("vector_config", {}) or {}
    dimensions = vector_config.get("dimensions", 1024)
    similarity_metric = vector_config.get("similarityMetric", "cosine")

    # Map our metric names to S3 Vectors distance metrics
    distance_map = {"l2": "euclidean", "cosine": "cosine", "euclidean": "euclidean"}
    distance_metric = distance_map.get(similarity_metric, "cosine")

    logger.info(
        "Creating S3 Vector index",
        extra={
            "physical_name": physical_name,
            "bucket": _s3v_bucket_name,
            "dimensions": dimensions,
            "distance_metric": distance_metric,
        },
    )
    _get_s3v_client().create_index(
        vectorBucketName=_s3v_bucket_name,
        indexName=physical_name,
        dimension=dimensions,
        distanceMetric=distance_metric,
        dataType="float32",
    )


def _register_vector_index_for_teardown(
    *, tenant_id: str, index_id: str, physical_name: str
) -> None:
    """Record an S3 Vector index so the sweeper removes it before the bucket.

    This is the only registration in this module, and the asymmetry is deliberate.
    An OpenSearch index lives inside the CloudFormation-owned domain and is
    destroyed with it, so registering one would add a row whose resource is already
    gone. An S3 VECTOR index lives inside a CloudFormation-owned vector BUCKET and
    is NOT destroyed with it — ``DeleteVectorBucket`` fails while an index remains
    — so an unregistered one does not leak quietly, it fails the stack delete.

    ``vector_bucket_name`` is carried in ``extra`` because an index is addressed as
    ``(bucket, index)``; the sweeper raises rather than silently skipping if it is
    absent.
    """
    if not _config_table_name or not _s3v_bucket_name:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=_config_table_name).register(
            tenant_id=tenant_id,
            service="indexes",
            resource_type=ResourceType.VECTOR_INDEX,
            physical_id=physical_name,
            parent_entity_id=index_id,
            extra={"vector_bucket_name": _s3v_bucket_name},
        )
    except Exception:  # noqa: BLE001 — never fail a provisioned index
        logger.exception(
            "Could not record the vector index for teardown",
            extra={"physical_name": physical_name, "index_id": index_id},
        )


# ---------------------------------------------------------------------------
# Main handler
# ---------------------------------------------------------------------------


@tracer.capture_method
def _process_event(detail: dict[str, Any]) -> None:
    """Core logic: read record, provision physical index, update status."""
    # Snake_case only — all publishers emit snake_case keys.
    index_id = detail.get("index_id", "")
    tenant_id = detail.get("tenant_id", "")

    if not index_id or not tenant_id:
        logger.error("Missing indexId or tenantId in event detail", extra={"detail": detail})
        return

    # 1. Read the index record
    record = _read_index(tenant_id, index_id)
    if not record:
        logger.error("Index record not found", extra={"index_id": index_id})
        return

    current_status = record.get("status", "")
    if current_status != "pending":
        logger.warning(
            "Index not in pending status, skipping",
            extra={"index_id": index_id, "status": current_status},
        )
        return

    version = record.get("version", 1)
    index_type = record.get("index_type", "")
    storage_backend = record.get("storage_backend", "")

    # 2. Transition to "creating"
    try:
        updated = _update_status(tenant_id, index_id, "creating", version)
        version = updated.get("version", version + 1)
    except Exception:
        logger.exception("Failed to transition to creating", extra={"index_id": index_id})
        return

    # 3. Generate physical name and provision
    physical_name = _generate_physical_name(tenant_id, index_type, index_id)

    try:
        if storage_backend == "opensearch" and index_type == "keyword":
            _create_opensearch_keyword(physical_name, record)
        elif storage_backend == "opensearch" and index_type == "vector":
            _create_opensearch_vector(physical_name, record)
        elif storage_backend == "s3_vector":
            _create_s3_vector(physical_name, record)
            # An S3 Vector index is the one runtime resource whose omission BLOCKS
            # a CloudFormation delete rather than merely leaking: the vector bucket
            # is CDK-owned (s3vectors.CfnVectorBucket) and DeleteVectorBucket fails
            # while any index remains inside it. Registered only for this backend —
            # OpenSearch indexes live inside the CFN-owned domain and go with it.
            _register_vector_index_for_teardown(
                tenant_id=tenant_id, index_id=index_id, physical_name=physical_name
            )
        else:
            raise ValueError(f"Unsupported backend/type: {storage_backend}/{index_type}")

        # 4a. Success — update to active
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        _update_status(
            tenant_id,
            index_id,
            "active",
            version,
            extra={"physical_index_name": physical_name, "provisioned_at": now},
        )

        publish_event(
            _SearchIndexCreated(
                tenant_id=tenant_id,
                index_id=index_id,
                index_type=index_type,
                storage_backend=storage_backend,
                physical_index_name=physical_name,
            )
        )

        logger.info(
            "Index provisioned successfully",
            extra={"index_id": index_id, "physical_name": physical_name},
        )

    except Exception as exc:
        # 4b. Failure — update to failed
        error_msg = str(exc)
        logger.exception(
            "Index provisioning failed",
            extra={"index_id": index_id, "error": error_msg},
        )

        try:
            _update_status(
                tenant_id,
                index_id,
                "failed",
                version,
                extra={"error_message": error_msg},
            )
        except Exception:
            logger.exception("Failed to update status to failed", extra={"index_id": index_id})

        publish_event(
            _SearchIndexFailed(
                tenant_id=tenant_id,
                index_id=index_id,
                index_type=index_type,
                storage_backend=storage_backend,
                error_message=error_msg,
            )
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """Lambda entry point for create-search-index worker."""
    detail = event.get("detail", {})
    _process_event(detail)
