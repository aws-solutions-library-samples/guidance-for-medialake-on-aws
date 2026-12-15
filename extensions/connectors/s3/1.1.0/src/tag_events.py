"""Job: object tags were put or deleted."""

from typing import Any

import event_publisher
import worker_runtime
from asset_client import _storage_location
from aws_lambda_powertools.metrics import MetricUnit
from s3_access import _fetch_object_tags
from s3_event_models import S3EventRecord
from worker_runtime import TENANT_ID, metrics, tracer


@tracer.capture_method
def handle_tags_put(record: S3EventRecord) -> dict[str, Any]:
    """Handle S3 tag change — emit for downstream reconciliation.

    Connector S3 object tags (key->value) are captured as the asset's ``source_tags``
    at registration (``POST /assets``). The Asset Service exposes no per-object
    source-tags update endpoint (``/assets/{id}/tags`` is editorial label tags), so
    ongoing object-tag changes are emitted as an event rather than PATCHed.
    """
    metrics.add_metric(name="TagSyncEvents", unit=MetricUnit.Count, value=1)

    tags = _fetch_object_tags(record.bucket.name, record.object.key, record.object.versionId)

    event_publisher._publish_connector_event(
        "AssetTagsSynced",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "tagOperation": "put",
            "tagCount": len(tags),
        },
    )

    return {
        "action": "tags_synced",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "tagOperation": "put",
        "tags": tags,
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_tags_delete(record: S3EventRecord) -> dict[str, Any]:
    """Handle S3 tag removal — emit for downstream reconciliation.

    See ``handle_tags_put``: object tags are the asset's ``source_tags`` (set at
    registration), not editorial label tags, so the change is emitted, not PATCHed.
    """
    event_publisher._publish_connector_event(
        "AssetTagsSynced",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "tagOperation": "delete",
        },
    )

    return {
        "action": "tags_synced",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "tagOperation": "delete",
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }
