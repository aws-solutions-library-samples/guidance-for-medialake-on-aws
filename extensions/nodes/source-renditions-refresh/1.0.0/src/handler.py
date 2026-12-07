"""source-renditions-refresh 1.0.0: a watched TAMS source's renditions, read whole
(live-source).

The TAMS Webhook Pipeline's default branch, on the store's catalogue events and on
``TamsSourceWatched`` / ``TamsRenditionsRefreshDue``:

1. reads the watched Source with the connector's read integration (members, flows,
   timeranges; about 12 store requests) and maps it with the shared mapping, ranking the
   roots with the rule to choose the playing rendition;
2. sends the snapshot only when every read returned and no limit was hit (F-48 / F-53):
   otherwise it sends nothing, removes nothing, counts ``SourceRenditionsSkipped{Reason}``
   and fails the run with the reason;
3. writes it with ``PUT /assets/{id}/source-renditions``, with the connector's effective
   ``renditionRefreshMinutes`` as the refresh interval (the playback gate allows twice it);
   a snapshot older than the one stored is refused by the route and ends
   ``skipped: stale``;
4. after a complete snapshot (written or unchanged) reports the scope
   (``PUT /connectors/{id}/sources/{ref}/scope``: the scope Sources, every Flow read, the
   playing rendition and its playing flows), so the connector maps the next hints and
   polls the playing flows.
"""

from __future__ import annotations

from typing import Any, NoReturn

from medialake_node_core import redaction
from medialake_node_core.service_urls import get_base_url
from shared_utilities.tams.nodes import (
    PROVIDER,
    NodeMetrics,
    Platform,
    PlatformCallError,
    StoreAccessError,
    connector_settings,
    open_store,
    rendition_refresh_seconds,
    store_failure,
)
from shared_utilities.tams.renditions import (
    DEFAULT_COMPLETE_AFTER_SECONDS,
    SnapshotError,
    read_snapshot,
)

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda, without the layer on the path
    import sys
    from pathlib import Path

    sys.path.insert(
        0, str(Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python")
    )
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )

STALE = "SOURCE_RENDITIONS_STALE"
#: SnapshotError kinds a retry may fix (a read that failed) and those it cannot.
_RETRYABLE_KINDS = frozenset({SnapshotError.INCOMPLETE})


def _raise(exc: PlatformCallError, what: str) -> NoReturn:
    message = f"{what}: {exc.status} {exc.code} {exc.message}"
    if exc.retryable:
        raise NodeTransientError(message) from None
    raise NodePermanentError(message) from None


def _register_secret(value: str) -> None:
    red = redaction.current()
    if red is not None:
        red.register(value, label="tams-integration")


def _required(params: dict[str, Any], name: str) -> str:
    value = str(params.get(name) or "").strip()
    if not value:
        raise NodePermanentError(f"the trigger declares no {name} in its event_params")
    return value


def _complete_after(connector: dict[str, Any]) -> int:
    value = connector_settings(connector).get("completeAfterSeconds")
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return DEFAULT_COMPLETE_AFTER_SECONDS
    return int(value)


def _skip_reason(exc: SnapshotError) -> str:
    if exc.kind == SnapshotError.LIMIT:
        return "limit"
    if exc.kind == SnapshotError.NOT_FOUND:
        return "not_found"
    if exc.code == "TAMS_NO_RENDITIONS":
        return "no_media"
    return "incomplete"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = inputs.data if isinstance(inputs.data, dict) else {}
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    connector_id = _required(params, "connector_id")
    source_ref = _required(params, "source_ref")
    asset_id = _required(params, "asset_id")
    metrics = NodeMetrics(connector_id)
    try:
        platform = Platform(ctx.http, get_base_url(), connector_id=connector_id)
    except (RuntimeError, PlatformCallError) as exc:
        raise NodePermanentError(f"this node cannot reach the platform API: {exc}") from None
    try:
        connector = platform.get_connector()
        asset = platform.get_asset(asset_id)
        store = open_store(platform, connector, write=False, register=_register_secret)
    except StoreAccessError as exc:
        raise NodePermanentError(f"{exc.code}: {exc.message}") from None
    except PlatformCallError as exc:
        _raise(exc, "the connector, the source asset or its read integration could not be used")

    try:
        snapshot = read_snapshot(
            store.client,
            source_ref,
            complete_after_seconds=_complete_after(connector),
            first_write=not asset.get("sourceRenditions"),
        )
    except SnapshotError as exc:
        metrics.renditions_skipped(_skip_reason(exc))
        error = NodeTransientError if exc.kind in _RETRYABLE_KINDS else NodePermanentError
        raise error(f"nothing was written: {exc.code} {exc.message}") from None
    except Exception as exc:  # noqa: BLE001 — classified, never swallowed
        failure = store_failure(exc)
        if failure is None:
            raise
        metrics.renditions_skipped("incomplete")
        error = NodeTransientError if failure.retryable else NodePermanentError
        raise error(f"nothing was written: {failure.code} {failure.message}") from None

    body = snapshot.body(
        provider=PROVIDER,
        source_ref=source_ref,
        store=store.host,
        endpoint=store.endpoint,
        refresh_interval_seconds=rendition_refresh_seconds(connector),
    )
    try:
        written = platform.put_source_renditions(asset_id, body)
    except PlatformCallError as exc:
        if exc.status == 409 and exc.code == STALE:
            ctx.logger.info(
                "source-renditions-refresh: a newer snapshot is stored",
                extra={"asset_id": asset_id, "connector_id": connector_id},
            )
            return NodeOutput(
                data={"asset_id": asset_id, "connector_id": connector_id, "skipped": "stale"}
            )
        _raise(exc, f"asset {asset_id}'s renditions could not be written")

    scope_reported = False
    if snapshot.playing_external_id and snapshot.playing_flow_ids:
        try:
            platform.put_scope(
                source_ref,
                source_ids=snapshot.scope_source_ids,
                flow_ids=snapshot.flow_ids,
                playing_external_id=snapshot.playing_external_id,
                playing_flow_ids=snapshot.playing_flow_ids,
            )
        except PlatformCallError as exc:
            _raise(exc, "the source's scope could not be reported")
        scope_reported = True
    ctx.logger.info(
        "source-renditions-refresh: snapshot written",
        extra={
            "asset_id": asset_id,
            "connector_id": connector_id,
            "renditions": len(snapshot.renditions),
            "changed": bool(written.get("changed")),
            "store_requests": snapshot.requests,
        },
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "connector_id": connector_id,
            "source_ref": source_ref,
            "changed": bool(written.get("changed")),
            "revision": written.get("revision"),
            "renditions": len(snapshot.renditions),
            "playing_external_id": snapshot.playing_external_id,
            "flow_ids": list(snapshot.flow_ids),
            "scope_reported": scope_reported,
            "store_requests": snapshot.requests,
        }
    )


__all__ = ["handler"]
