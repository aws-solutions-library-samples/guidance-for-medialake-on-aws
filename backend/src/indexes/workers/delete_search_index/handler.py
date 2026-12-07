"""Delete Search Index Worker — removes physical indexes asynchronously.

Triggered by ``SearchIndexDeleteRequested`` EventBridge events. Verifies
the record status is ``deleting``, removes the physical index from the
appropriate backend, updates the record to ``deleted`` with a 30-day TTL,
and publishes a ``SearchIndexDeleted`` event.
"""

from __future__ import annotations

import os
import time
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

_DELETE_TTL_DAYS = 30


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
    from opensearch_client import get_client

    return get_client()


# ---------------------------------------------------------------------------
# Domain event
# ---------------------------------------------------------------------------


@dataclass
class _SearchIndexDeleted:
    tenant_id: str = ""
    index_id: str = ""
    source: str = field(default="media-lake.indexes", init=False)
    detail_type: str = field(default="SearchIndexDeleted", init=False)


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
# Physical index deletion
# ---------------------------------------------------------------------------


@tracer.capture_method
def _delete_opensearch_index(physical_name: str) -> None:
    """Delete an OpenSearch index."""
    logger.info("Deleting OpenSearch index", extra={"physical_name": physical_name})
    client = _get_opensearch_client()
    client.indices.delete(index=physical_name, ignore=[404])


@tracer.capture_method
def _delete_s3_vector_index(physical_name: str) -> None:
    """Delete an S3 Vector Index."""
    logger.info(
        "Deleting S3 Vector index",
        extra={"physical_name": physical_name, "bucket": _s3v_bucket_name},
    )
    _get_s3v_client().delete_index(
        vectorBucketName=_s3v_bucket_name,
        indexName=physical_name,
    )


def _deregister_vector_index(*, tenant_id: str, physical_name: str) -> None:
    """Remove the runtime-resource row for a deleted S3 Vector index.

    Counterpart to the registration in the create worker. Best-effort: the index
    is already gone, and a stale row only costs the sweeper one already-absent
    delete.
    """
    if not _config_table_name:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=_config_table_name).deregister(
            tenant_id=tenant_id,
            service="indexes",
            resource_type=ResourceType.VECTOR_INDEX,
            physical_id=physical_name,
        )
    except Exception:  # noqa: BLE001 — best-effort bookkeeping
        logger.exception(
            "Could not deregister the vector index",
            extra={"physical_name": physical_name},
        )


# ---------------------------------------------------------------------------
# Main handler
# ---------------------------------------------------------------------------


@tracer.capture_method
def _process_event(detail: dict[str, Any]) -> None:
    """Core logic: verify status, delete physical index, update record."""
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
    if current_status != "deleting":
        logger.warning(
            "Index not in deleting status, skipping (stale event)",
            extra={"index_id": index_id, "status": current_status},
        )
        return

    version = record.get("version", 1)
    storage_backend = record.get("storage_backend", "")
    physical_name = record.get("physical_index_name", "")

    # 2. Delete the physical index
    if physical_name:
        if storage_backend == "opensearch":
            _delete_opensearch_index(physical_name)
        elif storage_backend == "s3_vector":
            _delete_s3_vector_index(physical_name)
            # Drop the runtime-resource row now that the index is gone. Without
            # this the sweeper would later attempt a delete on a missing index —
            # harmless, since not-found counts as deleted, but it leaves the
            # registry claiming a resource that no longer exists.
            _deregister_vector_index(tenant_id=tenant_id, physical_name=physical_name)
        else:
            logger.warning(
                "Unknown storage backend, skipping physical deletion",
                extra={"storage_backend": storage_backend},
            )

    # 3. Update status to deleted with TTL
    ttl = int(time.time()) + (_DELETE_TTL_DAYS * 86400)
    _update_status(tenant_id, index_id, "deleted", version, extra={"ttl": ttl})

    # 4. Publish event
    publish_event(_SearchIndexDeleted(tenant_id=tenant_id, index_id=index_id))

    logger.info(
        "Index deleted successfully",
        extra={"index_id": index_id, "physical_name": physical_name},
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """Lambda entry point for delete-search-index worker."""
    detail = event.get("detail", {})
    _process_event(detail)
