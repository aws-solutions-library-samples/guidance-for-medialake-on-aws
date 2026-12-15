"""S3 Connector Lambda handler 4.3.0.

Processes S3 events via SQS (EventBridge format only). This module is the Lambda entry point
(``handler.handler``) and the SQS record loop. Each kind of work lives in its own module and
is reached through the dispatch table in ``event_routing``:

    object_ingest            an object was created: classify, checksum, register
    multipart_intake         first-part intake for multipart uploads, aborted uploads
    delete_events            an object, version or delete marker was removed
    restore_events           an archived object's restore started, completed or expired
    storage_class_events     lifecycle transitions and Intelligent-Tiering moves
    tag_events               object tags put or deleted
    annotation_events        object annotations and ACL changes
    restore_version_command  platform command: copy an old version back as the newest
    tier_commands            storage-tiering commands from the Asset Service

Shared pieces: ``worker_runtime`` (settings, clients, per-record context), ``asset_client``
(Asset Service calls), ``event_publisher`` (connector events), ``checksum_gate``,
``s3_access`` (reads of the watched bucket) and ``s3_event_models``.

Settings: the connector's declared settings arrive as ``CONNECTOR_CONFIG``, the JSON the
connectors service validated against this version's template, set at provisioning and
pushed again on every change. A setting a test or a reload changes is read as
``worker_runtime.NAME``, never copied.

Event flow: S3 bucket -> EventBridge -> SQS queue -> this Lambda.

The names the 1.0.0 single-file handler exposed are re-exported below, so code that imports
them from ``handler`` keeps working. Settings and clients are not: read them from
``worker_runtime``.
"""

import contextlib
import json
import time
from datetime import UTC, datetime
from typing import Any

import asset_client  # noqa: F401

# Compatibility surface: what the 1.0.0 single-file handler exposed.
import breaker  # noqa: F401
import checksum_gate  # noqa: F401
import classifier  # noqa: F401
import delete_events  # noqa: F401
import event_publisher  # noqa: F401
import failure_store  # noqa: F401
import object_ingest  # noqa: F401
import prefix_filter  # noqa: F401
import s3_access  # noqa: F401
import worker_runtime
from annotation_events import (  # noqa: F401
    _annotation_names,
    handle_acl_updated,
    handle_annotation_put,
    handle_annotation_removed,
)
from asset_client import (  # noqa: F401
    _DEFAULT_MAX_RECEIVE,
    _DEFER_BASE_SECONDS,
    _DEFER_MAX_SECONDS,
    _RETENTION_SECONDS,
    FIRST_RECEIVED_FIELD,
    ROOT_DELETED,
    ROOT_NOT_ACCEPTING,
    AssetServiceIngestError,
    RootNotAcceptingError,
    _defer_root_not_accepting,
    _defer_seconds,
    _idempotency_key,
    _lookup_asset_by_location,
    _max_receive_count,
    _patch_location,
    _queue_url_for_arn,
    _register_location,
    _snake_keys,
    _storage_location,
    _to_snake,
)
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from checksum_gate import (  # noqa: F401
    _acquire_checksum,
    _can_hold_for_checksum,
    _checksum_compute_message,
    _hold_for_checksum,
    _native_checksums,
)
from delete_events import (  # noqa: F401
    _handle_version_removed,
    handle_delete_marker,
    handle_object_deleted,
)
from event_publisher import (  # noqa: F401
    _PUBLISH_ATTEMPTS,
    _RETRYABLE_PUBLISH_CODES,
    TRIGGER_OUTPUT_SCHEMA,
    _build_trigger_envelope,
    _deduplication_id,
    _publish_connector_event,
    _put_connector_events,
)
from event_routing import (  # noqa: F401
    _EVENTBRIDGE_TO_S3_EVENT,
    _UPLOAD_EVENT_FIELDS,
    EVENT_HANDLERS,
    _map_eventbridge_to_s3_event,
    _object_with_upload_data,
    _resolve_event_name,
    route_event,
)
from multipart_intake import (  # noqa: F401
    _GETPART_SKIP_CODES,
    _MP4_TOP_LEVEL_BOXES,
    PART_PROBE_BYTES,
    _announce_part,
    decodable_from_start,
    handle_part_uploaded,
    handle_upload_aborted,
)
from object_ingest import (  # noqa: F401
    INGESTED_DECISIONS,
    _ingest_to_asset_service,
    handle_object_created,
)
from restore_events import (  # noqa: F401
    handle_restore_completed,
    handle_restore_expired,
    handle_restore_initiated,
)
from restore_version_command import (  # noqa: F401
    _restore_version,
)
from s3_access import (  # noqa: F401
    _ACCESS_TIERS,
    _ANNOTATIONS_UNSUPPORTED,
    VERSION_LINK_ANNOTATION,
    _access_tier_from_event,
    _access_tier_from_head,
    _client_error_code,
    _current_storage_class,
    _current_version,
    _fetch_object_tags,
    _head_object,
    _iso,
    _object_is_visible,
    _read_version_link,
    _restore_expiry_from_head,
    _storage_class_from_head,
    _version_kwargs,
)
from s3_event_models import (  # noqa: F401
    S3Bucket,
    S3EventRecord,
    S3Object,
)
from storage_class_events import (  # noqa: F401
    handle_intelligent_tiering,
    handle_lifecycle_transition,
)
from tag_events import (  # noqa: F401
    handle_tags_delete,
    handle_tags_put,
)
from tier_commands import (  # noqa: F401
    _TIER_COMMANDS,
    COPY_PART_SIZE,
    COPY_SINGLE_CALL_LIMIT,
    TIER_TAG_KEY,
    _copy_class,
    _error_code,
    _multipart_copy,
    _restore_archived,
    _set_tier,
    _tiering_failed,
)
from worker_runtime import (  # noqa: F401
    ASSET_SERVICE_TIMEOUT,
    DEPLOYED_VERSION,
    EVENT_BUS_NAME,
    TENANT_ID,
    _current_history,
    _current_message,
    _current_replay_checksum,
    _current_s3_identity,
    _load_connector_config,
    _s3_event_identity,
    logger,
    metrics,
    tracer,
)

processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: SQSRecord) -> dict[str, Any]:
    """Handle a single SQS record containing an EventBridge S3 event.

    Expected SQS message body structure (EventBridge envelope):
    {
        "version": "0",
        "source": "aws.s3",
        "detail-type": "Object Created",
        "region": "us-east-1",
        "time": "2026-03-14T...",
        "detail": {
            "bucket": {"name": "my-bucket"},
            "object": {"key": "path/file.png", "size": 12345, "etag": "...",
                       "version-id": "...", "sequencer": "..."}
        }
    }

    No other input format is supported.
    """
    message_id = record.message_id
    logger.append_keys(message_id=message_id)

    try:
        body = json.loads(record.body)
    except json.JSONDecodeError as e:
        logger.warning("Invalid JSON in SQS message body", extra={"error": str(e)})
        metrics.add_metric(name="ParseErrors", unit=MetricUnit.Count, value=1)
        raise

    # Per-object invocation timing + origin for the Debug Console stream.
    # Origin precedence: an explicit ``_origin`` on the message body (set by the sync relay)
    # wins over the SQS-ARN heuristic, because a sync backfill is relayed onto the
    # connector's realtime ingestion queue and would otherwise be misread as realtime.
    _t0 = time.perf_counter()
    _origin = body.get("_origin") or _origin_for_arn(getattr(record, "event_source_arn", "") or "")
    _key = ""

    try:
        if body.get("_command") == "restore_version":
            # A platform command, not a storage event.
            return {"status": "success", "results": [_restore_version(body)]}
        if body.get("_command") in _TIER_COMMANDS:
            # A storage-tiering command from the asset service.
            return {"status": "success", "results": [_TIER_COMMANDS[body["_command"]](body)]}
        source = body.get("source", "")
        detail_type = body.get("detail-type", "")
        detail = body.get("detail", {})
        logger.debug(
            "Parsed SQS record",
            extra={
                "source": source,
                "detail_type": detail_type,
                "bucket": detail.get("bucket", {}).get("name", ""),
                "key": detail.get("object", {}).get("key", ""),
                "size": detail.get("object", {}).get("size"),
            },
        )

        if source != "aws.s3":
            logger.warning("Unexpected event source, skipping", extra={"source": source})
            return {"status": "skipped", "reason": "not_s3_event"}

        if "bucket" not in detail or "object" not in detail:
            logger.warning(
                "Missing bucket/object in EventBridge detail",
                extra={"detail_type": detail_type},
            )
            return {"status": "skipped", "reason": "missing_detail_fields"}

        s3_record = S3EventRecord(
            eventVersion="2.1",
            eventSource="aws:s3",
            awsRegion=body.get("region", "us-east-1"),
            eventTime=body.get("time", datetime.now(UTC).isoformat()),
            eventName=_resolve_event_name(detail_type, detail),
            s3={
                "bucket": {"name": detail["bucket"]["name"]},
                "object": _object_with_upload_data(detail),
            },
            deletionType=detail.get("deletion-type"),
            objectAnnotation=detail.get("object-annotation"),
            reason=detail.get("reason"),
            destinationAccessTier=detail.get("destination-access-tier"),
        )

        _key = s3_record.object.key
        logger.info(
            "Processing S3 event",
            extra={
                "bucket": s3_record.bucket.name,
                "key": _key,
                "event_name": s3_record.eventName,
            },
        )

        # Modify-replay overrides travel on the replayed message under `_overrides`.
        token = _current_history.set(body.get("_history") or None)
        queue_url = _queue_url_for_arn(getattr(record, "event_source_arn", "") or "")
        message_token = _current_message.set((body, queue_url) if queue_url else None)
        returned = body.get("_checksum")
        checksum_token = _current_replay_checksum.set(
            returned if isinstance(returned, dict) else None
        )
        try:
            result = route_event(s3_record, overrides=body.get("_overrides"), origin=_origin)
        finally:
            _current_history.reset(token)
            _current_message.reset(message_token)
            _current_replay_checksum.reset(checksum_token)
        # Invocation-stream summary: skipped-by-prefix vs ingested.
        _outcome = (
            "skipped"
            if (isinstance(result, dict) and result.get("action") == "skipped")
            else "ingested"
        )
        _log_invocation(_key, _origin, _outcome, None, _t0)
        return {"status": "success", "results": [result]}

    except RootNotAcceptingError:
        if _key:
            _log_invocation(_key, _origin, "deferred", ROOT_NOT_ACCEPTING, _t0)
        if _defer_root_not_accepting(record):
            return {"status": "deferred"}
        raise
    except Exception as e:
        logger.exception("Failed to process S3 event")
        metrics.add_metric(name="ProcessingErrors", unit=MetricUnit.Count, value=1)
        if _key:
            _log_invocation(_key, _origin, "failed", getattr(e, "error_code", "") or "", _t0)
        raise


# The realtime + manual-sync event-source mappings share this one function, so the native
# per-function Lambda metrics aggregate both. The origin split is therefore
# carried by an origin-tagged custom dimension derived from the delivering SQS queue.
_SYNC_QUEUE_MARKER = "sync"


def _origin_for_arn(arn: str) -> str:
    """Derive the ingest origin (``realtime`` | ``sync``) from an SQS source ARN.

    Defaults to ``realtime`` when the ARN is absent or unrecognised.
    """
    queue_name = (arn or "").rsplit(":", 1)[-1].lower()
    return "sync" if _SYNC_QUEUE_MARKER in queue_name else "realtime"


def _origin_for_event(event: dict[str, Any]) -> str:
    """Derive the ingest origin for a batch from its first record's SQS source ARN.

    A single invocation's records all arrive from one ESM (one queue), so the batch has a
    single origin.
    """
    records = event.get("Records") or []
    arn = (records[0].get("eventSourceARN") or "") if records else ""
    return _origin_for_arn(arn)


def _log_invocation(key: str, origin: str, outcome: str, error_code: str | None, t0: float) -> None:
    """Emit the structured per-object invocation summary the Debug Console stream reads (7.2).

    Flat ``invocation_*`` fields land at the top level of the Powertools JSON log, so a Logs
    Insights query can select them directly. Best-effort — never breaks record processing.
    """
    # Logging must never fail the handler.
    with contextlib.suppress(Exception):
        logger.info(
            "worker.invocation",
            extra={
                "invocation_object_key": key,
                "invocation_origin": origin,
                "invocation_outcome": outcome,
                "invocation_error_code": error_code or "",
                "invocation_duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            },
        )


@logger.inject_lambda_context()
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Main Lambda handler for S3 events via SQS."""
    # Fail-fast: the Worker cannot register anything without the Asset
    # Service target. Abort the whole batch with a clear error rather than silently
    # skipping ingestion — the SQS messages stay on the queue (not dropped) and the
    # misconfiguration is loud.
    if not worker_runtime.ASSET_SERVICE_URL:
        logger.error("ASSET_SERVICE_URL is not set — aborting (fail-fast)")
        raise RuntimeError("ASSET_SERVICE_URL is not configured; cannot ingest")
    # Without its settings the Worker would ingest every key, ignoring the connector's
    # filter and duplicate handling. The messages stay on the queue.
    if worker_runtime.CONNECTOR_CONFIG is None:
        logger.error("CONNECTOR_CONFIG is not set or is not a JSON object — aborting")
        raise RuntimeError("CONNECTOR_CONFIG is not configured; cannot ingest")

    batch_size = len(event.get("Records", []))
    logger.info(
        "Processing S3 event batch",
        extra={
            "batch_size": batch_size,
            "connector_id": worker_runtime.CONNECTOR_ID,
            "version": DEPLOYED_VERSION,
        },
    )
    logger.debug(
        "Handler config",
        extra={
            "asset_service_url": worker_runtime.ASSET_SERVICE_URL or "(not set)",
            "connector_config": worker_runtime.CONNECTOR_CONFIG,
        },
    )

    tracer.put_annotation("connector_id", worker_runtime.CONNECTOR_ID)
    tracer.put_annotation("version", DEPLOYED_VERSION)
    # Tag every metric in this flush with the batch's origin (realtime|sync) so health can
    # read a realtime-only error rate and sync backfills never skew realtime metrics (6.1/6.6).
    origin = _origin_for_event(event)
    tracer.put_annotation("origin", origin)
    metrics.add_dimension(name="Origin", value=origin)
    metrics.add_metric(name="BatchSize", unit=MetricUnit.Count, value=batch_size)

    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
