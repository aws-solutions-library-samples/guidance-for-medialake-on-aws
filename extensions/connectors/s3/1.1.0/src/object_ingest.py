"""Job: an object was created. Classify, take its checksum and register it with the Asset Service."""

import json
import os
from datetime import UTC, datetime
from typing import Any

import asset_client
import breaker
import checksum_gate
import classifier
import event_publisher
import failure_store
import prefix_filter as key_filter
import s3_access
import worker_runtime
from asset_client import (
    ROOT_DELETED,
    ROOT_NOT_ACCEPTING,
    AssetServiceIngestError,
    RootNotAcceptingError,
    _register_location,
    _storage_location,
)
from aws_lambda_powertools.metrics import MetricUnit, single_metric
from checksum_gate import _acquire_checksum, _can_hold_for_checksum, _hold_for_checksum
from event_publisher import _build_trigger_envelope
from four_axis import to_classification
from s3_access import (
    _fetch_object_tags,
    _iso,
    _read_version_link,
    _storage_class_from_head,
)
from s3_event_models import S3EventRecord
from worker_runtime import (
    DEPLOYED_VERSION,
    TENANT_ID,
    _current_history,
    _current_replay_checksum,
    logger,
    metrics,
    tracer,
)

#: Registration decisions that introduce NEW processable content into the
#: catalog — the only outcomes for which ``ObjectIngested`` is published
#: (each carries the minted/affected assetId). Everything else (no_op,
#: duplicate_review quarantine, duplicate_prevented, duplicate_merged,
#: storage_class_reconciled, reconciled / derived_representation pipeline
#: artifacts) is either nothing-new or pipeline-produced: publishing for
#: those fans out one guaranteed-failure or duplicate pipeline execution
#: per matching trigger.
INGESTED_DECISIONS = frozenset(
    {
        "new_asset",
        "independent",
        "duplicate_linked",
        "new_version",
        # An object linked as the next version of an asset is new content of THAT
        # asset: pipelines run on it as on any
        # new version.
        "version_of",
        "link_as_version",
        # The completion of a multipart upload whose asset was registered from its
        # first part. The part-time registration started no pipelines (the
        # object did not exist), so this is the first moment the content can be
        # processed and the moment ObjectIngested announces it.
        "upload_finalized",
    }
)


@tracer.capture_method
def handle_object_created(
    record: S3EventRecord,
    overrides: dict[str, Any] | None = None,
    origin: str = "realtime",
) -> dict[str, Any]:
    """Handle ObjectCreated events — classify, checksum, and ingest.

    ``overrides`` carries a modify-replay classification/dedup override, applied to
    the registration contract in ``_ingest_to_asset_service``. ``origin`` (``realtime`` |
    ``sync``) rides along so a terminal failure is filed in Human Review under the correct
    origin (sync failures are excluded from realtime health).
    """
    bucket = record.bucket
    obj = record.object

    # Key filter check
    prefix_filter = (worker_runtime.CONNECTOR_CONFIG or {}).get("prefixFilter")
    if not key_filter.matches_prefix_filter(obj.key, prefix_filter):
        logger.debug(
            "Object skipped by key filter",
            extra={"key": obj.key, "filter": prefix_filter},
        )
        metrics.add_metric(name="ObjectsSkipped", unit=MetricUnit.Count, value=1)
        return {"action": "skipped", "reason": "prefix_filter", "key": obj.key}

    # ONE HeadObject up front, reused for both the object's size and its real storage
    # class (it was already being called for the class alone, discarding ContentLength).
    #
    # The size matters because the SYNC/backfill path fabricates its event from an S3
    # Batch Operations manifest task, which carries only key/version/bucket — no size. The
    # sync relay filled that gap with a literal 0, so every backfilled object registered
    # size_bytes=0 (rendering "0 B" on its source_original representation) and was
    # classified against a zero size. HeadObject is the authoritative fallback: the event's
    # own size still wins when it reports one, so the realtime path is unchanged.
    head = s3_access._head_object(bucket.name, obj.key, obj.versionId)
    # `or` (not `is None`) on purpose: a 0 from the relay means "unknown", not "empty".
    # A genuinely empty object still resolves to 0 via HeadObject's ContentLength.
    size = obj.size or head.get("ContentLength")

    # Classify the object (enhanced with magic bytes + ffprobe)
    classification = classifier.classify_object(obj.key, size, bucket=bucket.name)
    logger.debug(
        "Classification result",
        extra={
            "key": obj.key,
            "mediaType": classification.get("mediaType"),
            "format": classification.get("format"),
            "mimeType": classification.get("mimeType"),
            "confidence": classification.get("confidence"),
            "grouping": classification.get("grouping"),
            "eventSize": obj.size,
            "resolvedSize": size,
        },
    )

    # Acquire the S3-native CRC64NVME checksum
    checksum_info = _acquire_checksum(bucket.name, obj.key, obj.versionId)
    returned = _current_replay_checksum.get() or {}
    if (
        not checksum_info.get("value")
        and returned.get("value")
        and (returned.get("versionId") or None) == (obj.versionId or None)
    ):
        # A held version back from the checksum worker with its CRC64NVME.
        checksum_info = {**checksum_info, "algorithm": "CRC64NVME", "value": returned["value"]}
    logger.debug(
        "Checksum acquired",
        extra={
            "key": obj.key,
            "algorithm": checksum_info.get("algorithm"),
            "has_value": checksum_info.get("value") is not None,
            "eTag": checksum_info.get("eTag"),
        },
    )

    now = datetime.now(UTC).isoformat()
    result = {
        "action": "ingest",
        "storageLocation": _storage_location(
            bucket.name,
            obj.key,
            region=record.awsRegion,
            version_id=obj.versionId,
        ),
        "size": size,
        # The event's ETag first: it names the version this event is about (3.5.1).
        "eTag": obj.eTag or checksum_info.get("eTag"),
        "checksum": {
            "algorithm": checksum_info.get("algorithm"),
            "value": checksum_info.get("value"),
        },
        "versionId": obj.versionId,
        "nativeChecksums": checksum_info.get("native") or [],
        "sequencer": obj.sequencer,
        "classification": classification,
        "objectTags": _fetch_object_tags(bucket.name, obj.key, obj.versionId),
        "versionOf": _read_version_link(bucket.name, obj.key, obj.versionId),
        # When storage wrote this object version: orders it among the asset's versions.
        "objectModifiedAt": _iso(head.get("LastModified")) or record.eventTime,
        "connector": {
            "id": worker_runtime.CONNECTOR_ID,
            "tenantId": TENANT_ID,
            "version": DEPLOYED_VERSION,
        },
        "eventTime": record.eventTime,
        "processedAt": now,
        "status": "processed",
    }
    # Carry a modify-replay override into the registration contract.
    if overrides:
        result["_overrides"] = overrides
    # S3 carries the uploadId on CompleteMultipartUpload's Object Created.
    # Informational on the completion registration: identity is the storage_uri.
    if obj.uploadId:
        result["uploadId"] = obj.uploadId
    # Capture the object's REAL S3 storage class at intake (from the HeadObject taken above)
    # so the Asset Service records the true effective_storage_class instead of a hardcoded
    # STANDARD. This also lets a later `copy-object --storage-class` change be reconciled on
    # the NO_OP re-ingest path: a manual/copy class change emits 'Object Created' (reason
    # CopyObject), NOT 'Object Storage Class Changed' (which only S3 Lifecycle transitions
    # emit).
    result["storageLocation"]["storageClass"] = _storage_class_from_head(head)

    hashless = not checksum_info.get("value")

    # Register with the Asset Service (the handler refuses to start without its URL).
    logger.debug(
        "Ingesting to Asset Service",
        extra={"url": worker_runtime.ASSET_SERVICE_URL, "key": obj.key},
    )
    asset_id, decision = _ingest_to_asset_service(result, origin=origin)
    registered = result.pop("_registered", None) or {}
    # No native CRC64NVME → the async generate-on-absent compute, after
    # the registration, because the registration decides which kind: a version
    # the Asset Service could not decide without it (hash_pending) is held and
    # comes back with the checksum; any other is registered now and the checksum
    # attached later (best-effort, non-blocking).
    if decision == "hash_pending":
        _hold_for_checksum(
            bucket.name,
            obj.key,
            _register_location(result["storageLocation"]),
            obj.versionId,
            registered,
        )
    elif hashless:
        checksum_gate._enqueue_checksum_compute(
            bucket.name, obj.key, _register_location(result["storageLocation"]), obj.versionId
        )
    # Imported older versions were recorded without a hash (only the current one
    # was read): each gets its own compute, attached to its version row.
    if asset_id and int(registered.get("historyVersions") or 0) > 0:
        for older in _current_history.get() or []:
            vid = (older or {}).get("versionId") if isinstance(older, dict) else None
            if vid:
                checksum_gate._enqueue_checksum_compute(
                    bucket.name,
                    obj.key,
                    _register_location(result["storageLocation"]),
                    vid,
                    history_of=asset_id,
                )
    result["decision"] = decision

    # Publish ObjectIngested — snake_case detail per the Media Lake service event
    # convention; pipeline EventBridge triggers filter on detail.tenant_id /
    # asset_type and the first execution node REQUIRES detail.asset_id.
    #
    # Only decisions that put NEW processable content into the catalog announce
    # an ingest (INGESTED_DECISIONS — each carries an assetId). A quarantined
    # duplicate (duplicate_review), an idempotent re-ingest (no_op), a rejected
    # copy (duplicate_prevented / terminal_rejected), a merged location, a
    # storage-class reconcile, or a pipeline-produced artifact
    # (reconciled / derived_representation) previously still published — without
    # asset_id — fanning out one guaranteed NodePermanentError execution per
    # matching pipeline (every default media pipeline).
    # Suppressing no_op here is also what stops the realtime+sync overlap from
    # running the same pipelines twice for one object.
    #
    should_publish = decision in INGESTED_DECISIONS

    if should_publish:
        # The same gate counts the intake. Emitting ObjectsIngested *before* the
        # registration call counted every object that then failed (raise → partial
        # batch failure → SQS redrive → counted AGAIN) plus every quarantined /
        # no-op decision, so the metric overstated what actually entered the catalog.
        metrics.add_metric(name="ObjectsIngested", unit=MetricUnit.Count, value=1)
        # Per-media-type breakdown is emitted as an ISOLATED metric (single_metric) so the
        # flush-wide dimensions stay exactly {ConnectorId, TenantId, Origin}. That keeps
        # ObjectsIngested + the error metrics queryable by connector+origin for the health
        # realtime error rate (6.1/6.6) — a flush-wide MediaType dimension would fragment
        # them into a per-type dimension set that a {ConnectorId, Origin} query can't match.
        with single_metric(
            name="ObjectsIngestedByType",
            unit=MetricUnit.Count,
            value=1,
            namespace=os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Connectors"),
        ) as m:
            if worker_runtime.CONNECTOR_ID:
                m.add_dimension(name="ConnectorId", value=worker_runtime.CONNECTOR_ID)
            m.add_dimension(name="MediaType", value=classification["mediaType"])

        logger.debug(
            "Publishing ObjectIngested event",
            extra={
                "key": obj.key,
                "mediaType": classification["mediaType"],
                "size": size,
                "decision": decision,
            },
        )
        ingested_detail: dict[str, Any] = {
            "storage_location": result["storageLocation"],
            "size": size,
            "asset_type": classification["mediaType"],
            "asset_sub_type": classification.get("format", ""),
            "mime_type": classification.get("mimeType", ""),
            # "finalized" when this completes an upload whose first part already
            # announced the asset (ObjectIngestStarted). A trigger that starts runs on
            # both events uses it to start once per object, not twice.
            "ingest_phase": "finalized" if decision == "upload_finalized" else "ingested",
        }
        if asset_id:
            ingested_detail["asset_id"] = asset_id
        # The version this ingest is: pipeline
        # triggers can filter on decision (versions: first_only matches new_asset
        # only), and a run is pinned to this representation version.
        ingested_detail["decision"] = decision
        pin = None
        if registered.get("representationId") and registered.get("versionId"):
            pin = {
                "representationId": str(registered["representationId"]),
                "versionId": str(registered["versionId"]),
            }
            ingested_detail["representation_id"] = pin["representationId"]
            ingested_detail["representation_version_id"] = pin["versionId"]
        if obj.versionId:
            ingested_detail["object_version_id"] = obj.versionId
        # The canonical trigger envelope. The pipelines trigger worker reads the SUBJECT
        # from here and refuses an event without it — a location on the payload is not a
        # subject, because a URI is a cached authorization and storage decision that
        # goes stale. The flat fields above stay for EventBridge rule filtering
        # (detail.asset_type) and for consumers that are not the trigger worker.
        ingested_detail["envelope"] = _build_trigger_envelope(
            origin_kind="connector",
            subject_asset_ids=[asset_id] if asset_id else [],
            params={"connectorId": worker_runtime.CONNECTOR_ID},
            representation_pin=pin,
        )
        event_publisher._publish_connector_event("ObjectIngested", ingested_detail)
        if decision == "upload_finalized":
            # The upload a run may be paused on (wait-for-ingest) has landed: the
            # async job router resumes every run waiting on this asset, and a trigger
            # can also start runs from it. Same envelope as ObjectIngested.
            event_publisher._publish_connector_event(
                "ObjectIngestCompleted",
                {
                    **ingested_detail,
                    "ingest_status": "completed",
                    "upload_id": result.get("uploadId") or "",
                },
            )
    else:
        metrics.add_metric(name="IngestEventSuppressed", unit=MetricUnit.Count, value=1)
        logger.info(
            "ObjectIngested suppressed — no new content entered the catalog",
            extra={
                "key": obj.key,
                "decision": decision,
                "asset_id": asset_id,
            },
        )

    # Advisory grouping signal: when the object is part of a multi-file set
    # (package root/member or a companion), emit GroupingCandidateDetected so a future
    # merge step has the signal. The connector NEVER coalesces — each object already
    # minted its own Asset above. Emit-only this release (no consumer wired).
    grouping = classification.get("grouping", "standalone")
    if grouping != "standalone":
        grouping_detail: dict[str, Any] = {
            "storage_location": result["storageLocation"],
            "grouping": grouping,
            "group_key": classification.get("groupKey"),
            "media_type": classification["mediaType"],
        }
        if asset_id:
            grouping_detail["asset_id"] = asset_id
        event_publisher._publish_connector_event("GroupingCandidateDetected", grouping_detail)

    return result


@tracer.capture_method
def _ingest_to_asset_service(result: dict, origin: str = "realtime") -> tuple[str | None, str]:
    """Register the object via the four-axis decision-rule endpoint.

    3.0.0: ONE idempotent ``POST /assets`` carrying the four-axis
    RegisterAssetRequest. The Asset Service decision rule (keyed on the canonical
    storage_uri + content hash + object tags) routes new_asset / no_op / new_version /
    reconcile / derivative / grouping_candidate server-side — the connector no longer
    looks up by-location or branches between create / replace / patch.

    Returns ``(asset_id, decision)``: the minted/matched ``assetId`` (or ``None``)
    plus the server's decision string, so the caller can decide whether the object
    actually entered the catalog (see ``INGESTED_DECISIONS``) before announcing it
    via ``ObjectIngested``. ``decision`` is ``"disabled"`` when the integration is
    off and ``"terminal_rejected"`` on a terminal 4xx routed to Human Review.

    Raises:
        AssetServiceIngestError: on a TRANSIENT failure — the call times out, is
            unreachable, or returns a 5xx. This propagates to the batch processor so
            the SQS record becomes a partial-batch failure (redrive -> DLQ) instead of
            being silently acknowledged and dropped. A 4xx (permanent rejection) is
            logged and returns no asset id (no retry), leaving the asset unregistered.
    """
    if not worker_runtime.ASSET_SERVICE_URL:
        logger.warning(
            "Asset Service integration disabled (ASSET_SERVICE_URL not set) — skipping ingest"
        )
        return None, "disabled"

    classification = to_classification(result.get("classification") or {})
    # Modify-replay override: apply the operator's three-axis correction on top of
    # the (re)classification before it feeds POST /assets.
    overrides = result.get("_overrides") or {}
    class_override = overrides.get("classification") or {}
    for _axis in ("mediaType", "format", "grouping", "groupKey"):
        if class_override.get(_axis) is not None:
            classification[_axis] = class_override[_axis]

    body: dict[str, Any] = {
        "source": "connector",
        "storageLocation": _register_location(result["storageLocation"]),
        "classification": classification,
        "connectorId": worker_runtime.CONNECTOR_ID,
    }
    # Forward the object's size (and eTag) so the Asset Service records the
    # representation's size_bytes instead of leaving it null. result["size"]
    # comes from the S3 event / HeadObject at intake.
    if result.get("size") is not None:
        body["size"] = result["size"]
    if result.get("eTag"):
        body["eTag"] = result["eTag"]
    # The S3 ordering token, so the Asset Service can drop an event older than the one
    # it already applied. The
    # object version itself rides the Location (``storageLocation.versionId``).
    if result.get("sequencer"):
        body["sequencer"] = result["sequencer"]
    history = _current_history.get()
    if history:
        # The sync's S3 ``versionId`` is the provider object version on the wire.
        body["history"] = [
            {
                ("objectVersionId" if k == "versionId" else k): v
                for k, v in item.items()
                if v is not None
            }
            for item in history
            if isinstance(item, dict) and item.get("versionId")
        ]
    if (
        worker_runtime.VERSION_RETENTION
        and worker_runtime.VERSION_RETENTION.get("max_versions") is not None
    ):
        body["versionRetention"] = {
            "maxVersions": int(worker_runtime.VERSION_RETENTION["max_versions"]),
            "source": str(worker_runtime.VERSION_RETENTION.get("source") or ""),
        }
    checksum = result.get("checksum") or {}
    if checksum.get("value"):
        body["checksum"] = {
            "algorithm": checksum.get("algorithm", "CRC64NVME"),
            "value": checksum["value"],
        }
    elif not _can_hold_for_checksum():
        # Without a CRC64NVME a same-size version may be the same bytes, and the Asset
        # Service holds it (hash_pending) until the checksum is known. This event
        # cannot be held (it came back once already, or there is no compute queue),
        # so it asks for a decision without the hash.
        body["checksumUnavailable"] = True
    if result.get("nativeChecksums"):
        body["nativeChecksums"] = result["nativeChecksums"]
    object_tags = result.get("objectTags")
    if object_tags:
        body["objectTags"] = object_tags
    if result.get("versionOf"):
        body["versionOf"] = result["versionOf"]
    if result.get("objectModifiedAt"):
        body["objectModifiedAt"] = result["objectModifiedAt"]
    # Multipart-upload intake: a part-time registration says so, which is
    # what makes the Asset Service mint a ``receiving`` Location that starts no
    # pipelines, and finalize it when the completion registration arrives.
    if result.get("uploadId"):
        body["uploadId"] = result["uploadId"]
    if result.get("uploadStatus"):
        body["uploadStatus"] = result["uploadStatus"]
    # A modify-replay dedup override wins over the connector's configured strategy.
    # ALWAYS forward the configured strategy — including independent_copy: the server
    # treats an ABSENT strategy as link_and_review (the default), so the previous
    # skip-independent_copy special case made that strategy unreachable (every
    # same-content ingest quarantined instead of minting a standalone copy).
    strategy = (overrides.get("dedup") or {}).get("strategy") or (
        worker_runtime.CONNECTOR_CONFIG or {}
    ).get("dedupStrategy")
    if strategy:
        body["dedupStrategy"] = strategy

    uri = result["storageLocation"].get("uri")

    # Circuit breaker: if the Asset Service has been failing, fail fast so the
    # SQS message redrives instead of piling load on a struggling service. A breaker-open
    # short-circuit is TRANSIENT (redrives), and the fleet-visible state is exposed to the UI.
    try:
        breaker.guard()
    except breaker.BreakerOpenError:
        metrics.add_metric(name="AssetServiceBreakerOpen", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Asset Service breaker OPEN — failing fast for SQS retry",
            extra={"uri": uri},
        )
        raise AssetServiceIngestError("Asset Service circuit breaker is OPEN") from None

    status, resp = asset_client._asset_service_request("POST", "/assets", body)
    if status == 0:
        # Connection failure or read timeout — TRANSIENT. Raise so the SQS record is
        # retried (redrive -> DLQ after maxReceiveCount) instead of being silently
        # acknowledged as success and permanently dropped from the catalog.
        breaker.on_failure()
        metrics.add_metric(name="AssetServiceUnavailable", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Asset Service unavailable (timeout/connection) — raising for SQS retry",
            extra={"uri": uri},
        )
        raise AssetServiceIngestError("Asset Service unavailable (timeout or connection error)")
    if status >= 500:
        # Server-side error — TRANSIENT. Retry.
        breaker.on_failure()
        metrics.add_metric(name="AssetServiceServerError", unit=MetricUnit.Count, value=1)
        logger.warning(
            "Asset Service returned a server error — raising for SQS retry",
            extra={"status": status, "uri": uri, "response": resp},
        )
        raise AssetServiceIngestError(f"Asset Service returned status {status}")

    # A response (2xx or 4xx) means the Asset Service is LIVE — the breaker recovers.
    breaker.on_success()
    refusal_code = (
        (resp.get("error") or {}).get("code") if isinstance(resp.get("error"), dict) else None
    )
    if status == 409 and refusal_code == ROOT_NOT_ACCEPTING:
        # The connector's root does not accept new objects right now. Not a failure:
        # the record is kept and retried later (see ``_defer_root_not_accepting``).
        raise RootNotAcceptingError(str((resp.get("error") or {}).get("message") or ""))
    if status == 410 and refusal_code == ROOT_DELETED:
        # The connector was deleted; nothing will ever register this object through it.
        metrics.add_metric(name="RootDeletedDropped", unit=MetricUnit.Count, value=1)
        logger.warning("Connector deleted; dropping the object", extra={"uri": uri})
        return None, "root_deleted"
    if status < 200 or status >= 300:
        # 4xx — extract the error code and classify it.
        error_code = (
            ((resp.get("error") or {}).get("code") if isinstance(resp.get("error"), dict) else None)
            or resp.get("errorCode")
            or "VALIDATION_ERROR"
        )
        metrics.add_metric(name="AssetServiceRejected", unit=MetricUnit.Count, value=1)

        # A throttling 4xx (429) or a retryable code is transient — raise so the SQS
        # record redrives (retry → Tier-1 DLQ) rather than being escalated on the first try.
        if status == 429 or not failure_store.is_terminal(error_code):
            logger.warning(
                "Asset Service returned a retryable 4xx — raising for SQS retry",
                extra={"status": status, "uri": uri, "error_code": error_code},
            )
            raise AssetServiceIngestError(
                f"Asset Service returned retryable {status} ({error_code})"
            )

        # Terminal — write DIRECTLY to the Human Review store and ack (no retry). If the
        # store write fails, raise so the batch item fails and Tier-1 catches it (no drop).
        try:
            failure_store.write_terminal_failure(
                tenant_id=TENANT_ID,
                connector_id=worker_runtime.CONNECTOR_ID,
                storage_uri=uri,
                error_code=error_code,
                original_event=json.dumps(result.get("storageLocation")),
                origin=origin,
            )
            metrics.add_metric(name="TerminalFailureToHumanReview", unit=MetricUnit.Count, value=1)
            logger.error(
                "Asset Service rejected ingest (terminal 4xx) — routed to Human Review",
                extra={"status": status, "uri": uri, "error_code": error_code},
            )
        except Exception as e:
            logger.error(
                "Human Review write failed after terminal 4xx — raising for SQS retry",
                extra={"status": status, "uri": uri, "error": str(e)},
            )
            raise AssetServiceIngestError(
                f"Human Review write failed after terminal {status}: {e}"
            ) from e
        return None, "terminal_rejected"
    data = resp.get("data") or {}
    decision = data.get("decision")
    asset_id = data.get("assetId")
    # Which representation version the registration landed on, for the trigger pin.
    result["_registered"] = data
    logger.info(
        "Registered object via decision rule",
        extra={
            "status": status,
            "decision": decision,
            "asset_id": asset_id,
            "uri": result["storageLocation"].get("uri"),
        },
    )
    return asset_id, str(decision or "")
