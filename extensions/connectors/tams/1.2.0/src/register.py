"""Registering a watched source's asset (live-source).

When a source is watched the connectors API invokes the worker (``observe``,
asynchronously). Watching is what asks for the source's timeline, renditions, analysis,
derived assets, search and per-asset permissions, so this is when the asset is created,
with one idempotent call; preview needs no asset.

1. **Read and map** the source with :func:`shared_utilities.tams.renditions.read_snapshot`
   and the rule (the same read the ``source-renditions-refresh`` node runs, with the
   resolver's limits; no topology probe). A missing Source is ``404 SOURCE_NOT_FOUND``; a
   limit hit ``409 TAMS_TOPOLOGY_LIMIT_EXCEEDED``; a source with no media-bearing
   rendition ``409 WAITING_FOR_TAMS_MEDIA``. A Source this deployment wrote for a derived
   asset is ``409 SOURCE_CREATED_BY_MEDIA_LAKE``. Nothing is registered then.
2. **Register** the source asset (``POST /assets`` with the ``source://`` location). The
   locator's ``flowId`` is ``playing_external_id``: the root ``multi`` flow for muxed, the
   collector for split (a hint only; nothing reads it back).
3. **Store** ``SOURCESTATE#``: the asset id, the store's host, ``clock`` and
   ``clock_offset_seconds`` (the connector's store-clock settings; every tick keeps them
   current), the scope
   (``renditions_scope_source_ids``, ``flow_ids``, ``playing_external_id``,
   ``playing_flow_ids``) and ``renditions_requested_at``, then publish
   ``TamsSourceWatched``, so the TAMS Webhook Pipeline writes the first snapshot and the
   Default TAMS Pipeline gets its first media event with the next delivery or poll. The
   timeline is not written here.

A failure is recorded on the row (``error {origin: store_read}``) and answered.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import tams_events as ev
from aws_lambda_powertools import Logger
from errors import WorkerError
from platform_api import Platform, PlatformError
from shared_utilities.event_constants import EventTypes
from shared_utilities.tams.derived_source import created_by_this_deployment, origin_label_of
from shared_utilities.tams.renditions import Snapshot, SnapshotError, read_snapshot
from source_location import store_for
from state import (
    STORE_READ,
    WATCHING,
    SourceState,
    cleared,
    failed,
    load_source,
    update_state,
)

logger = Logger(service="tams-connector", child=True)

#: How the Source's media time maps to wall time: TAMS timestamps are TAI seconds from
#: the Unix epoch.


def refuse_own_source(source: Any, deployment: str) -> None:
    """Refuse a Source this deployment created for a derived asset: it already is one."""
    if created_by_this_deployment(source, deployment):
        raise WorkerError(
            409,
            "SOURCE_CREATED_BY_MEDIA_LAKE",
            f"This source is already in Media Lake, as a derived asset of {origin_label_of(source)}",
        )


def _snapshot(client: Any, source_ref: str, *, now: datetime, complete_after: int) -> Snapshot:
    try:
        snapshot = read_snapshot(
            client, source_ref, now=now, complete_after_seconds=complete_after, first_write=True
        )
    except SnapshotError as exc:
        if exc.kind == SnapshotError.NOT_FOUND:
            raise WorkerError(404, "SOURCE_NOT_FOUND", "The TAMS Source does not exist") from None
        if exc.kind == SnapshotError.LIMIT:
            raise WorkerError(409, "TAMS_TOPOLOGY_LIMIT_EXCEEDED", exc.message) from None
        if exc.code == "TAMS_NO_RENDITIONS":
            raise WorkerError(
                409, "WAITING_FOR_TAMS_MEDIA", "The source has no media yet"
            ) from None
        cause = exc.__cause__
        if cause is not None:
            raise cause from None  # the store's own failure, mapped by the caller
        raise WorkerError(502, "STORE_RESPONSE_INVALID", exc.message) from None
    if not snapshot.playing_external_id or not snapshot.playing_flow_ids:
        raise WorkerError(409, "WAITING_FOR_TAMS_MEDIA", "The source has no media yet")
    return snapshot


def _media_of(snapshot: Snapshot) -> tuple[str, str | None]:
    playing = next(
        r for r in snapshot.renditions if r.get("external_id") == snapshot.playing_external_id
    )
    technical = playing.get("technical") or {}
    return ("video" if "video" in technical else "audio"), technical.get("format")


def register(
    source_ref: str,
    *,
    table: Any,
    pk: str,
    platform: Platform,
    store: Callable[[], tuple[Any, str]],
    store_error: Callable[[BaseException], WorkerError],
    deployment: str,
    complete_after_seconds: int,
    clock_kind: str,
    clock_offset_seconds: float,
    mode: str,
    now: datetime,
    metrics: ev.EventMetrics | None = None,
    publisher: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Register one watched source's asset and publish ``TamsSourceWatched``."""
    row = load_source(table, pk, source_ref)
    if not row or str(row.get("status") or "") != WATCHING:
        return {"sourceRef": source_ref, "skipped": "not watched"}
    stamp = ev.iso(now)
    try:
        client, endpoint = store()
        source = client.get_source(source_ref)
        if source is None:
            raise WorkerError(404, "SOURCE_NOT_FOUND", "The TAMS Source does not exist")
        refuse_own_source(source, deployment)
        snapshot = _snapshot(client, source_ref, now=now, complete_after=complete_after_seconds)
        media_type, media_format = _media_of(snapshot)
        asset_id = platform.register_source_asset(
            source_id=source_ref,
            endpoint=endpoint,
            flow_id=str(snapshot.playing_external_id),
            title=str(row.get("label") or getattr(source, "label", None) or source_ref),
            media_type=media_type,
            media_format=media_format,
        )
    except PlatformError as exc:
        error = WorkerError(
            exc.status if 400 <= exc.status < 500 else 502,
            exc.code or "PLATFORM_UNAVAILABLE",
            str(exc),
        )
        _record(table, pk, source_ref, stamp, error)
        raise error from None
    except WorkerError as exc:
        _record(table, pk, source_ref, stamp, exc)
        raise
    except Exception as exc:  # noqa: BLE001 — a store failure of any kind is recorded
        error = store_error(exc)
        _record(table, pk, source_ref, stamp, error)
        raise error from None

    store_token = store_for(endpoint)

    def decide(state: SourceState) -> tuple[dict[str, Any], None]:
        return {
            "asset_id": asset_id,
            "store": store_token,
            "clock": clock_kind,
            "clock_offset_seconds": clock_offset_seconds,
            "renditions_scope_source_ids": tuple(snapshot.scope_source_ids),
            "flow_ids": tuple(snapshot.flow_ids),
            "playing_external_id": snapshot.playing_external_id,
            "playing_flow_ids": tuple(snapshot.playing_flow_ids),
            "renditions_requested_at": stamp,
            "observed_at": stamp,
            **cleared(state, STORE_READ, now=stamp),
        }, None

    state, _ = update_state(table, pk, source_ref, decide)
    logger.info("Source asset registered", extra={"source_ref": source_ref, "asset_id": asset_id})
    watched_at = str(row.get("added_at") or stamp)
    pending = ev.build(
        EventTypes.TAMS_SOURCE_WATCHED,
        ev.Envelope(
            tenant_id=str(getattr(platform, "tenant_id", "")),
            connector_id=str(getattr(platform, "connector_id", "")),
            asset_id=asset_id,
            source_ref=source_ref,
            store=store_token,
            mode=mode,
        ),
        tams_event_type=None,
        observed_by=ev.WATCH,
        observed_at=now,
        deduplication_id=ev.watch_key(
            str(getattr(platform, "connector_id", "")), source_ref, watched_at
        ),
    )
    kwargs: dict[str, Any] = {"metrics": metrics}
    if publisher is not None:
        kwargs["publisher"] = publisher
    if not ev.publish([pending], **kwargs):
        # The tick's refresh-due check asks for the first snapshot instead: forget the
        # request this registration stamped, so it is due at once.
        update_state(
            table,
            pk,
            source_ref,
            lambda s: (
                {
                    "renditions_requested_at": None,
                    **failed(
                        s, "EVENT_PUBLISH_FAILED", "An event could not be published", "publish"
                    ),
                },
                None,
            ),
            state=state,
        )
    return {
        "sourceRef": source_ref,
        "assetId": asset_id,
        "playingExternalId": snapshot.playing_external_id,
        "playingFlowIds": list(snapshot.playing_flow_ids),
    }


def _record(table: Any, pk: str, source_ref: str, observed_at: str, error: WorkerError) -> None:
    logger.warning(
        "Source registration failed", extra={"source_ref": source_ref, "code": error.code}
    )
    update_state(
        table,
        pk,
        source_ref,
        lambda s: (
            {"observed_at": observed_at, **failed(s, error.code, error.message, STORE_READ)},
            None,
        ),
    )
