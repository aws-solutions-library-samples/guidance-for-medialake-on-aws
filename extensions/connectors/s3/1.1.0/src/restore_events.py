"""Job: an archived object's restore started, completed or expired."""

from typing import Any

import asset_client
import event_publisher
import s3_access
import worker_runtime
from asset_client import _storage_location
from aws_lambda_powertools.metrics import MetricUnit
from s3_access import _restore_expiry_from_head
from s3_event_models import S3EventRecord
from worker_runtime import TENANT_ID, metrics, tracer


@tracer.capture_method
def handle_restore_initiated(record: S3EventRecord) -> dict[str, Any]:
    """Handle Glacier restore initiation."""
    metrics.add_metric(name="RestoresInitiated", unit=MetricUnit.Count, value=1)

    asset_client._patch_location(
        record.bucket.name,
        record.object.key,
        "storage-status",
        {"status": "restore_initiated"},
    )
    event_publisher._publish_connector_event(
        "AssetRestoreInitiated",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "restore_initiated",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_restore_completed(record: S3EventRecord) -> dict[str, Any]:
    """Handle Glacier restore completion.

    The restored copy's expiry (``x-amz-restore`` on HEAD) travels with the status so
    the catalog can read the Location as offline again once it passes, even if the
    ``ObjectRestore:Delete`` event never arrives.
    """
    metrics.add_metric(name="RestoresCompleted", unit=MetricUnit.Count, value=1)

    fields: dict[str, Any] = {"status": "restore_completed"}
    expiry = _restore_expiry_from_head(
        s3_access._head_object(record.bucket.name, record.object.key, record.object.versionId)
    )
    if expiry:
        fields["restoreExpiry"] = expiry
    asset_client._patch_location(record.bucket.name, record.object.key, "storage-status", fields)
    event_publisher._publish_connector_event(
        "AssetRestoreCompleted",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "restore_completed",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_restore_expired(record: S3EventRecord) -> dict[str, Any]:
    """Handle restored copy expiration."""
    metrics.add_metric(name="RestoresExpired", unit=MetricUnit.Count, value=1)

    asset_client._patch_location(
        record.bucket.name,
        record.object.key,
        "storage-status",
        {"status": "restore_expired"},
    )
    event_publisher._publish_connector_event(
        "AssetRestoreExpired",
        {"storageLocation": _storage_location(record.bucket.name, record.object.key)},
    )

    return {
        "action": "restore_expired",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }
