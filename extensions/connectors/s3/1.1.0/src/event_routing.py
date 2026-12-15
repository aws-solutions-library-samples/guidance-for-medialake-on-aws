"""Event routing: S3 event name -> job, through one dispatch table."""

from types import ModuleType
from typing import Any

import annotation_events
import delete_events
import multipart_intake
import object_ingest
import restore_events
import storage_class_events
import tag_events
from s3_event_models import S3EventRecord
from worker_runtime import _current_s3_identity, _s3_event_identity, logger

# S3 event name prefixes mapped to the job (module) and the function in it that handle them.
#
# ORDER MATTERS: routing is startswith() in insertion order, and
# "ObjectRemoved:DeleteMarkerCreated".startswith("ObjectRemoved:Delete") is True: with
# Delete first, every marker creation routed to the PERMANENT-delete handler and
# tombstoned with cause=byte_removal, making it unrestorable (found live by the
# delete/restore suite). The longer, more specific prefix must come first.
EVENT_HANDLERS: dict[str, tuple[ModuleType, str]] = {
    "ObjectCreated:": (object_ingest, "handle_object_created"),
    "ObjectRemoved:DeleteMarkerCreated": (delete_events, "handle_delete_marker"),
    "ObjectRemoved:Delete": (delete_events, "handle_object_deleted"),
    "ObjectRestore:Post": (restore_events, "handle_restore_initiated"),
    "ObjectRestore:Completed": (restore_events, "handle_restore_completed"),
    "ObjectRestore:Delete": (restore_events, "handle_restore_expired"),
    "LifecycleTransition": (storage_class_events, "handle_lifecycle_transition"),
    "IntelligentTiering": (storage_class_events, "handle_intelligent_tiering"),
    "ObjectTagging:Put": (tag_events, "handle_tags_put"),
    "ObjectTagging:Delete": (tag_events, "handle_tags_delete"),
    "ObjectAcl:Put": (annotation_events, "handle_acl_updated"),
    "ObjectAnnotation:Put": (annotation_events, "handle_annotation_put"),
    "ObjectAnnotation:Delete": (annotation_events, "handle_annotation_removed"),
    # Multipart-upload intake (S3 GetPart): S3's part-created and abort events.
    "MultipartUpload:PartUploaded": (multipart_intake, "handle_part_uploaded"),
    "MultipartUpload:Aborted": (multipart_intake, "handle_upload_aborted"),
}


def route_event(
    record: S3EventRecord,
    overrides: dict[str, Any] | None = None,
    origin: str = "realtime",
) -> dict[str, Any]:
    """Route S3 event to appropriate handler based on eventName.

    ``overrides`` (from a modify-replay ``_overrides`` block) are forwarded only to
    the ObjectCreated ingest handler. ``origin`` (``realtime`` | ``sync``) is
    likewise forwarded so a terminal registration failure is filed under the right origin.
    """
    event_name = record.eventName
    logger.debug(
        "Routing event",
        extra={
            "event_name": event_name,
            "bucket": record.bucket.name,
            "key": record.object.key,
        },
    )

    token = _current_s3_identity.set(
        f"{event_name}|{identity}"
        if (identity := _s3_event_identity(record.bucket.name, record.object))
        else None
    )
    try:
        for prefix, (job, handler_name) in EVENT_HANDLERS.items():
            if event_name.startswith(prefix) or event_name == prefix:
                # Looked up on the module at call time, as the single-file handler did.
                handler_fn = getattr(job, handler_name)
                logger.debug(
                    "Matched handler",
                    extra={"handler": handler_name, "event_name": event_name},
                )
                if handler_name == "handle_object_created":
                    return handler_fn(record, overrides=overrides, origin=origin)
                if handler_name == "handle_part_uploaded":
                    return handler_fn(record, origin=origin)
                return handler_fn(record)
    finally:
        _current_s3_identity.reset(token)

    logger.info("Unhandled event type", extra={"event_name": event_name})
    return {"action": "ignored", "event": event_name, "status": "skipped"}


_EVENTBRIDGE_TO_S3_EVENT: dict[str, str] = {
    "Object Created": "ObjectCreated:Put",
    "Object Deleted": "ObjectRemoved:Delete",
    "Object Restore Initiated": "ObjectRestore:Post",
    "Object Restore Completed": "ObjectRestore:Completed",
    "Object Restore Expired": "ObjectRestore:Delete",
    "Object Tags Added": "ObjectTagging:Put",
    "Object Tags Deleted": "ObjectTagging:Delete",
    "Object Storage Class Changed": "LifecycleTransition",
    "Object Access Tier Changed": "IntelligentTiering",
    "Object ACL Updated": "ObjectAcl:Put",
    "Object Annotation Created": "ObjectAnnotation:Put",
    "Object Annotation Removed": "ObjectAnnotation:Delete",
    # Multipart-upload intake. S3 sends one part-created event per UploadPart
    # and one aborted event per AbortMultipartUpload (no event for
    # CreateMultipartUpload). The provisioner's event pattern routes the same names.
    "Object Multipart Upload Part Created": "MultipartUpload:PartUploaded",
    "Object Multipart Upload Aborted": "MultipartUpload:Aborted",
}


def _map_eventbridge_to_s3_event(detail_type: str) -> str:
    """Map EventBridge detail-type to S3 event name."""
    return _EVENTBRIDGE_TO_S3_EVENT.get(detail_type, f"Unknown:{detail_type}")


def _resolve_event_name(detail_type: str, detail: dict[str, Any]) -> str:
    """Resolve the S3 event name, disambiguating the two "Object Deleted" variants.

    EventBridge's "Object Deleted" covers TWO distinct S3 events distinguished only by
    ``detail["deletion-type"]``: a delete MARKER creation ("Delete Marker Created" — a
    reversible hide on a versioned bucket) vs a permanent version removal ("Permanently
    Deleted"). Collapsing both onto ``ObjectRemoved:Delete`` recorded delete-marker
    tombstones with the wrong cause (byte_removal), which made them unrestorable —
    delete and restore broke.
    """
    if detail_type == "Object Deleted" and detail.get("deletion-type") == "Delete Marker Created":
        return "ObjectRemoved:DeleteMarkerCreated"
    return _map_eventbridge_to_s3_event(detail_type)


#: ``multipart-upload-event-data`` fields carried onto the object block.
_UPLOAD_EVENT_FIELDS = ("upload-id", "part-number", "part-size", "part-etag")


def _object_with_upload_data(detail: dict[str, Any]) -> dict[str, Any]:
    """The detail's object block plus its multipart-upload identity.

    S3 keeps the upload id (and, on part events, the part number, size and ETag) in
    ``detail.multipart-upload-event-data``, beside the object block rather than in it.
    """
    obj = dict(detail["object"])
    upload = detail.get("multipart-upload-event-data") or {}
    for field in _UPLOAD_EVENT_FIELDS:
        if upload.get(field) is not None:
            obj[field] = upload[field]
    return obj
