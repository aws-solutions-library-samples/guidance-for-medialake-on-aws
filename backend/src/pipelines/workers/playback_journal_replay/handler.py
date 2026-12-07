"""Playback journal → event-stream replay tool.

The event-rebuild half of the recovery contract: the S3 journal is the
authoritative durable event history and OpenSearch is REBUILDABLE from it.
This worker replays journal batches into an event index with original
timestamps, deterministic IDs, and causal/order fields intact — the events
are re-projected verbatim, never re-derived — deduplicating by distinct
event ID (journal objects legitimately contain cross-batch duplicates).

Manually invoked (no event source) — this is drill/recovery tooling, not a
delivery path. Payload::

    {
        "tenant_id":       optional — one tenant's partition only
        "event_date_from": optional inclusive YYYY-MM-DD
        "event_date_to":   optional inclusive YYYY-MM-DD
        "target_alias":    optional — a versioned rebuild index/alias;
                           defaults to the live write alias (safe: the
                           projection is create-only, so replaying into the
                           live stream only fills holes)
        "dry_run":         optional — scan + count, write nothing
    }

Returns explicit accounting for drill validation ("validate
event-ID sets, order, and coverage samples"): objects read, events seen,
distinct IDs, created, duplicates.

Bounded per invocation: replays at most ``_MAX_OBJECTS`` journal objects
and returns ``next_token`` — the last journal KEY processed, not an S3
continuation token — so a large journal is replayed by repeated
invocation rather than one Lambda hitting its timeout mid-write. The
caller passes it back and the next slice resumes with ``StartAfter``.
"""

from __future__ import annotations

import gzip
import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.playback_mappings import EVENTS_WRITE_ALIAS, JOURNAL_EVENTS_PREFIX

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_JOURNAL_BUCKET = os.environ.get("PLAYBACK_JOURNAL_BUCKET", "")

#: Journal objects per invocation — bounded so a large journal is replayed by
#: repeated invocation (continuation token in/out), never a mid-write timeout.
_MAX_OBJECTS = 500
#: Events per bulk call — matches the live writer's SQS batch scale.
_PROJECT_BATCH_SIZE = 500

_s3_client = None
_os_client = None


def _get_s3():
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        import boto3  # noqa: PLC0415

        _s3_client = boto3.client("s3")
    return _s3_client


def _get_os_client():
    global _os_client  # noqa: PLW0603
    if _os_client is None:
        from opensearch_client import get_client  # noqa: PLC0415

        _os_client = get_client()
    return _os_client


def _list_prefix(payload: dict[str, Any]) -> str:
    """Narrowest listable journal layout prefix for the requested scope."""
    prefix = JOURNAL_EVENTS_PREFIX
    tenant_id = str(payload.get("tenant_id") or "")
    if tenant_id:
        prefix = f"{prefix}tenant_id={tenant_id}/"
    return prefix


def _event_date_of_key(key: str) -> str:
    for part in key.split("/"):
        if part.startswith("event_date="):
            return part[len("event_date=") :]
    return ""


def _in_date_range(key: str, date_from: str, date_to: str) -> bool:
    event_date = _event_date_of_key(key)
    if not event_date:
        return False
    if date_from and event_date < date_from:
        return False
    return not (date_to and event_date > date_to)


def _read_batch(bucket: str, key: str, s3_client: Any) -> list[dict[str, Any]]:
    """Read one ``batch-*.ndjson.gz`` journal object back into events."""
    body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    events: list[dict[str, Any]] = []
    for line in gzip.decompress(body).decode("utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if isinstance(event, dict) and event.get("event_id"):
            events.append(event)
    return events


def replay(
    payload: dict[str, Any], *, bucket: str, s3_client: Any, os_client: Any
) -> dict[str, Any]:
    """Scan, dedup, and re-project one bounded slice of the journal."""
    from infra.event_projection import project_events_create_only  # noqa: PLC0415

    target_alias = str(payload.get("target_alias") or EVENTS_WRITE_ALIAS)
    dry_run = bool(payload.get("dry_run", False))
    date_from = str(payload.get("event_date_from") or "")
    date_to = str(payload.get("event_date_to") or "")

    list_kwargs: dict[str, Any] = {
        "Bucket": bucket,
        "Prefix": _list_prefix(payload),
        "MaxKeys": 1000,
    }
    # Resume exclusively AFTER the last key this tool actually processed — not
    # after the last page it listed. `ContinuationToken` is PAGE-level, so
    # breaking out of a page at `_MAX_OBJECTS` and then handing back
    # `NextContinuationToken` skipped every remaining key in that page. With
    # MaxKeys 1000 against _MAX_OBJECTS 500 that dropped keys 501-1000 on the
    # FIRST invocation of any journal holding more than 500 objects, and the run
    # still reported success — silently defeating the rebuild guarantee.
    #
    # `next_token` is therefore a journal KEY, not an opaque S3 token. Filtered
    # keys are re-listed on the next invocation and skipped again, which is cheap
    # and, unlike the old behaviour, never loses one.
    if payload.get("next_token"):
        list_kwargs["StartAfter"] = str(payload["next_token"])

    keys: list[str] = []
    next_token: str | None = None
    while len(keys) < _MAX_OBJECTS:
        resp = s3_client.list_objects_v2(**list_kwargs)
        contents = resp.get("Contents", [])
        for obj in contents:
            key = str(obj["Key"])
            if not key.endswith(".ndjson.gz"):
                continue
            if (date_from or date_to) and not _in_date_range(key, date_from, date_to):
                continue
            keys.append(key)
            if len(keys) >= _MAX_OBJECTS:
                # Mid-page stop: the next slice must start after THIS key.
                next_token = key
                break
        if len(keys) >= _MAX_OBJECTS:
            break
        if not resp.get("IsTruncated") or not contents:
            next_token = None
            break
        # Whole page considered, so it is safe to advance past its last key.
        list_kwargs["StartAfter"] = str(contents[-1]["Key"])

    # Rebuild tooling deduplicates by DISTINCT event ID — journal
    # objects legitimately contain cross-batch duplicates. Dedup spans the
    # whole invocation slice (the create-only projection converges the rest
    # across invocations).
    seen_ids: set[str] = set()
    events_seen = 0
    pending: list[dict[str, Any]] = []
    created = 0
    duplicates = 0

    def _flush() -> None:
        nonlocal created, duplicates
        if not pending or dry_run:
            pending.clear()
            return
        result = project_events_create_only(
            pending, os_client, target_alias=target_alias, raise_on_hard_failure=True
        )
        created += result["created"]
        duplicates += result["duplicates"]
        pending.clear()

    for key in keys:
        for event in _read_batch(bucket, key, s3_client):
            events_seen += 1
            event_id = str(event["event_id"])
            if event_id in seen_ids:
                continue
            seen_ids.add(event_id)
            pending.append(event)
            if len(pending) >= _PROJECT_BATCH_SIZE:
                _flush()
    _flush()

    return {
        "target_alias": target_alias,
        "dry_run": dry_run,
        "objects_read": len(keys),
        "events_seen": events_seen,
        "distinct_event_ids": len(seen_ids),
        "created": created,
        "duplicates": duplicates,
        # Continuation for the next invocation; None = journal slice exhausted.
        "next_token": next_token,
    }


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Manual-invoke entry point for the journal-to-event replay drill."""
    if not _JOURNAL_BUCKET:
        raise RuntimeError("PLAYBACK_JOURNAL_BUCKET is not configured")
    result = replay(
        event or {},
        bucket=_JOURNAL_BUCKET,
        s3_client=_get_s3(),
        os_client=_get_os_client(),
    )
    # ``extra=result`` would collide with reserved LogRecord attributes
    # ("created" is stdlib-logging's record timestamp) and raise KeyError —
    # found live on the first replay drill. Nest the payload instead.
    logger.info("Playback journal replay slice complete", extra={"replay": result})
    return result
