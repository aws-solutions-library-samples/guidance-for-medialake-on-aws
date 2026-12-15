"""Job: lifecycle transitions and Intelligent-Tiering moves reported by S3."""

from typing import Any

import asset_client
import event_publisher
import s3_access
import worker_runtime
from asset_client import _storage_location
from aws_lambda_powertools.metrics import MetricUnit
from s3_access import (
    _access_tier_from_event,
    _access_tier_from_head,
    _current_storage_class,
    _storage_class_from_head,
)
from s3_event_models import S3EventRecord
from worker_runtime import TENANT_ID, metrics, tracer


@tracer.capture_method
def handle_lifecycle_transition(record: S3EventRecord) -> dict[str, Any]:
    """Handle storage class transition."""
    metrics.add_metric(name="LifecycleTransitions", unit=MetricUnit.Count, value=1)

    asset_client._patch_location(
        record.bucket.name,
        record.object.key,
        "storage-class",
        {
            "storageClass": _current_storage_class(
                record.bucket.name, record.object.key, record.object.versionId
            )
        },
    )
    event_publisher._publish_connector_event(
        "AssetStorageClassChanged",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "transitionSource": "lifecycle",
        },
    )

    return {
        "action": "storage_class_changed",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "transitionSource": "lifecycle",
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }


@tracer.capture_method
def handle_intelligent_tiering(record: S3EventRecord) -> dict[str, Any]:
    """Handle Intelligent Tiering events.

    The object's class stays ``INTELLIGENT_TIERING`` across these events; what moves is
    its *access tier*, and Archive Access / Deep Archive Access need a restore before a
    GET. HEAD's ``ArchiveStatus`` names the archive tiers; when it is absent the event's
    destination access tier is used, and failing both the object is in a frequent /
    infrequent tier, which is online.
    """
    metrics.add_metric(name="IntelligentTieringEvents", unit=MetricUnit.Count, value=1)

    head = s3_access._head_object(record.bucket.name, record.object.key, record.object.versionId)
    fields: dict[str, Any] = {"storageClass": _storage_class_from_head(head)}
    access_tier = _access_tier_from_head(head) or _access_tier_from_event(record)
    if access_tier:
        fields["accessTier"] = access_tier
    asset_client._patch_location(record.bucket.name, record.object.key, "storage-class", fields)
    event_publisher._publish_connector_event(
        "AssetStorageClassChanged",
        {
            "storageLocation": _storage_location(record.bucket.name, record.object.key),
            "transitionSource": "intelligent_tiering",
        },
    )

    return {
        "action": "storage_class_changed",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "transitionSource": "intelligent_tiering",
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }
