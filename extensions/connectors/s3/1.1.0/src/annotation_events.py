"""Job: object annotations and ACL changes."""

from typing import Any

import worker_runtime
from asset_client import _storage_location
from aws_lambda_powertools.metrics import MetricUnit
from object_ingest import handle_object_created
from s3_access import VERSION_LINK_ANNOTATION
from s3_event_models import S3EventRecord
from worker_runtime import TENANT_ID, logger, metrics, tracer


def _annotation_names(value: dict[str, Any] | list[dict[str, Any]] | None) -> list[str]:
    """The annotation names an annotation event carries, from either payload shape."""
    items = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    return [str(item.get("name")) for item in items if isinstance(item, dict) and item.get("name")]


@tracer.capture_method
def handle_annotation_put(record: S3EventRecord) -> dict[str, Any]:
    """An annotation was written on an object version.

    Only ``medialake.version-of`` matters: it re-runs registration for the version it
    was written on, so the Asset Service links the object into the named asset (or
    merges the standalone asset it already is into it). Any other annotation is
    acknowledged and ignored.
    """
    names = _annotation_names(record.objectAnnotation)
    if VERSION_LINK_ANNOTATION not in names:
        return {
            "action": "annotation_ignored",
            "annotation": ",".join(names),
            "status": "skipped",
        }
    metrics.add_metric(name="VersionLinkAnnotations", unit=MetricUnit.Count, value=1)
    created = S3EventRecord(
        eventVersion=record.eventVersion,
        eventSource=record.eventSource,
        awsRegion=record.awsRegion,
        eventTime=record.eventTime,
        eventName="ObjectCreated:Annotation",
        s3=record.s3,
    )
    result = handle_object_created(created)
    result["trigger"] = "annotation"
    return result


@tracer.capture_method
def handle_annotation_removed(record: S3EventRecord) -> dict[str, Any]:
    """Removing a version-link annotation does not unlink: recorded only."""
    names = _annotation_names(record.objectAnnotation)
    if VERSION_LINK_ANNOTATION in names:
        logger.info(
            "Version-link annotation removed; the link stays (unlink from the UI)",
            extra={"key": record.object.key},
        )
    return {"action": "annotation_removed", "annotation": ",".join(names), "status": "processed"}


@tracer.capture_method
def handle_acl_updated(record: S3EventRecord) -> dict[str, Any]:
    """Handle S3 object ACL update."""
    metrics.add_metric(name="AclUpdateEvents", unit=MetricUnit.Count, value=1)

    return {
        "action": "acl_updated",
        "storageLocation": _storage_location(record.bucket.name, record.object.key),
        "connector": {"id": worker_runtime.CONNECTOR_ID, "tenantId": TENANT_ID},
        "eventTime": record.eventTime,
        "status": "processed",
    }
