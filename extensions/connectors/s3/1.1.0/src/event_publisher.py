"""Publishing connector events (``ObjectIngested`` and the rest) to the event bus."""

import hashlib
import json
import random
import time
from typing import Any

import boto3
import worker_runtime
from asset_client import _snake_keys
from worker_runtime import DEPLOYED_VERSION, EVENT_BUS_NAME, TENANT_ID, _current_s3_identity, logger

#: EventsV2 put_events attempts per batch, and the error codes worth retrying.
_PUBLISH_ATTEMPTS = 6


_RETRYABLE_PUBLISH_CODES = frozenset({"Throttling", "ThrottlingException", "InternalFailure"})


_events_v2_client = None


def _deduplication_id(source: str, detail_type: str, identity: str) -> str:
    """``sha256(source|detail_type|identity)``: the platform rule with the
    S3 event identity in place of an event id."""
    return hashlib.sha256(f"{source}|{detail_type}|{identity}".encode()).hexdigest()


def _put_connector_events(Entries: list[dict[str, Any]]) -> dict[str, Any]:  # noqa: N803
    """``put_events`` on EventsV2 when ``EVENT_BUS_ARN`` names a V2 bus, else classic.

    Returns the classic response shape (``FailedEntryCount``, ``Entries``) either way.
    On V2 each entry is grouped per connector, as the shared publisher groups
    ``media-lake.connectors`` events; ``DEDUPLICATED`` is not a failure.
    """
    global _events_v2_client  # noqa: PLW0603
    if ":event-busv2/" not in worker_runtime.EVENT_BUS_ARN:
        classic = [{k: v for k, v in e.items() if not k.startswith("_")} for e in Entries]
        return worker_runtime._get_events_client().put_events(Entries=classic)
    if _events_v2_client is None:
        _events_v2_client = boto3.client("eventbridgev2")
    v2_entries = []
    for entry in Entries:
        try:
            detail = json.loads(entry.get("Detail") or "{}")
        except (TypeError, ValueError):
            detail = {}
        tenant = str(detail.get("tenant_id") or "_")
        group = f"{tenant}:connector:{detail.get('connector_id') or worker_runtime.CONNECTOR_ID}"[
            :128
        ]
        system_metadata: dict[str, str] = {"EventGroupId": group}
        if entry.get("_dedup_identity"):
            system_metadata["DeduplicationId"] = _deduplication_id(
                entry["Source"], entry["DetailType"], entry["_dedup_identity"]
            )
        v2_entries.append(
            {
                "Source": entry["Source"],
                "DetailType": entry["DetailType"],
                "Detail": entry.get("Detail") or "{}",
                "SystemMetadata": system_metadata,
            }
        )
    # A burst (a full sync) gets entries refused with Throttling. Those are
    # retried with backoff, only the refused ones, so an ingested object still
    # starts its pipeline.
    results: list[dict[str, Any]] = [{} for _ in v2_entries]
    pending = list(range(len(v2_entries)))
    for attempt in range(_PUBLISH_ATTEMPTS):
        if attempt:
            time.sleep(min(2.0, 0.1 * 2**attempt) * (0.5 + random.random()))
        response = _events_v2_client.put_events(
            EventBusArn=worker_runtime.EVENT_BUS_ARN, Entries=[v2_entries[i] for i in pending]
        )
        retry = []
        for i, r in zip(pending, response.get("Entries") or [], strict=False):
            results[i] = r
            if r.get("ErrorCode") in _RETRYABLE_PUBLISH_CODES:
                retry.append(i)
        pending = retry
        if not pending:
            break
    failed = [r for r in results if r.get("ErrorCode") and r.get("ErrorCode") != "DEDUPLICATED"]
    return {"FailedEntryCount": len(failed), "Entries": results}


TRIGGER_OUTPUT_SCHEMA = "trigger-output/3"


def _build_trigger_envelope(
    *,
    origin_kind: str,
    subject_asset_ids: list[str] | None = None,
    params: dict[str, Any] | None = None,
    triggered_by: str = "",
    representation_pin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical ``trigger-output/3`` envelope.

    ``subject`` is the FIRST subject and ``subjects`` is the whole list, so a
    single-subject consumer never has to know whether it was handed a fan-out.

    A subject is a platform ``Ref``: ``{"kind": "asset", "assetId"}``
    for an object the connector ingested. The ``kind`` is what lets the trigger worker
    tell an asset from an asset segment or an entity without probing keys.
    """
    ids = [str(asset_id) for asset_id in (subject_asset_ids or []) if asset_id]
    subjects: list[dict[str, Any]] = [{"kind": "asset", "assetId": asset_id} for asset_id in ids]
    # The source representation version this event announces, beside the reference
    # (never on it: a ref is identity). The trigger worker keeps it, and node core
    # resolves exactly this version.
    if representation_pin and subjects:
        subjects[0] = {**subjects[0], "metadata": {"representation": dict(representation_pin)}}
    return {
        "schema": TRIGGER_OUTPUT_SCHEMA,
        "subject": subjects[0] if subjects else None,
        "subjects": subjects,
        "params": dict(params or {}),
        "origin": {"kind": origin_kind, "triggeredBy": triggered_by},
    }


def _publish_connector_event(event_type: str, detail: dict) -> None:
    """Publish a snake_case event to EventBridge (fire-and-forget).

    Media Lake service events use snake_case detail keys — matching every other
    domain's events and the pipeline EventBridge trigger patterns, which filter on
    ``detail.tenant_id`` / ``detail.asset_type`` (see
    ``pipelines/domain/trigger_provisioner.py``). Detail keys are recursively
    snake_cased here so individual handlers can keep their internal (camelCase)
    shapes while the published event stays convention-compliant.

    NOTE: this is the EVENT path only — the Asset Service API request bodies built
    in ``_ingest_to_asset_service`` intentionally stay camelCase (the REST contract).

    The ``envelope`` key is EXEMPT from the snake_case pass: it is the canonical
    ``trigger-output/3`` envelope, whose keys are camelCase by contract because the
    trigger worker and every other consumer read them that way.
    """
    try:
        # The trigger envelope is a VERSIONED CROSS-SERVICE CONTRACT with its own key
        # convention (camelCase: assetId, triggeredBy), so it is lifted out before the
        # recursive snake_case and put back verbatim.
        #
        # Without this, `assetId` became `asset_id`, `subject_ids()` read no subject,
        # and `parse_envelope()` REJECTED the event outright — so the trigger worker
        # refused every connector-originated start and no connector-triggered pipeline
        # could run. Both conventions are correct; they simply must not be conflated.
        envelope = detail.get("envelope")
        enriched = _snake_keys({k: v for k, v in detail.items() if k != "envelope"})
        if envelope is not None:
            enriched["envelope"] = envelope
        enriched["connector_id"] = worker_runtime.CONNECTOR_ID
        enriched["tenant_id"] = TENANT_ID
        enriched["version"] = DEPLOYED_VERSION
        response = _put_connector_events(
            Entries=[
                {
                    "Source": "media-lake.connectors",
                    "DetailType": event_type,
                    "EventBusName": EVENT_BUS_NAME,
                    "Detail": json.dumps(enriched),
                    "_dedup_identity": _current_s3_identity.get(),
                }
            ]
        )
        # put_events returns HTTP 200 even when individual entries fail; a
        # non-zero FailedEntryCount means the event was silently dropped (the
        # pipeline trigger would never fire), so surface it instead of swallowing.
        if response.get("FailedEntryCount"):
            logger.warning(
                "Event publish reported failed entries",
                extra={"type": event_type, "entries": response.get("Entries", [])},
            )
    except Exception as e:
        logger.warning("Failed to publish event", extra={"error": str(e), "type": event_type})
