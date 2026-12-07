"""derived-source-attach 1.0.0: a covered derived asset plays its own store Source
(live-source).

After ``derived-source-write`` on the Default TAMS Pipeline, for each derived asset whose
own store Source now covers its range:

1. ``POST /assets`` with the same ``derivedFrom`` and the ``source://{store}/{id}``
   location of its own Source (locator ``{sourceRef, endpoint, flowId}``, ``flowId`` the
   Source's root Flow). The assets service writes the asset's one ``derived_source``
   rendition (``source/original`` and ``proxy/viewing``) and its identity location in one
   transaction and publishes ``AssetSourceRenditionsChanged``, so no pipeline trigger
   reacts. A repeated attach with the same location is a no-op.
2. ``PUT /assets/{id}/source-renditions`` with that one rendition as the store describes
   it (one snapshot read of the derived Source, ``tams.flow/1`` facts with the
   ``medialake.*`` tags), refreshed daily.

Reads the store with the connector's read integration; writes nothing to it.
"""

from __future__ import annotations

from typing import Any, NoReturn

from medialake_node_core import redaction
from medialake_node_core.service_urls import get_base_url
from shared_utilities.tams.nodes import (
    PROVIDER,
    Platform,
    PlatformCallError,
    StoreAccessError,
    open_store,
    store_failure,
)
from shared_utilities.tams.renditions import SnapshotError, read_snapshot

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

#: The derived asset's one rendition (decision 8).
PURPOSES = ["source/original", "proxy/viewing"]
#: Its own Source changes no more once closed: a daily refresh is enough.
REFRESH_INTERVAL_SECONDS = 86400


def _raise(exc: PlatformCallError, what: str) -> NoReturn:
    message = f"{what}: {exc.status} {exc.code} {exc.message}"
    if exc.retryable:
        raise NodeTransientError(message) from None
    raise NodePermanentError(message) from None


def _register_secret(value: str) -> None:
    red = redaction.current()
    if red is not None:
        red.register(value, label="tams-integration")


def renditions_body(
    client: Any, *, derived_source_id: str, root_flow_id: str, host: str, endpoint: str
) -> dict[str, Any]:
    """The renditions route body for a derived asset: its own Source's one rendition."""
    snapshot = read_snapshot(client, derived_source_id)
    renditions = [dict(r) for r in snapshot.renditions if r.get("external_id") == root_flow_id]
    if not renditions:
        raise NodeTransientError(
            "DERIVED_SOURCE_INCOMPLETE: the derived Source's root Flow is not readable yet"
        )
    rendition = renditions[0]
    rendition["purposes"] = list(PURPOSES)
    # Only a covered (closed) range reaches this node, so its Source is complete by
    # construction (state stopped). The snapshot alone may still read it as
    # growing, because the attach runs within completeAfterSeconds of the last segment and
    # the daily refresh would leave it so for a day; a growing rendition also loses its
    # duration from search and the asset card.
    if rendition.get("state") == "growing":
        rendition["state"] = "stopped"
        span = rendition.get("timerange") or {}
        if "start" in span and "end" in span:
            technical = dict(rendition.get("technical") or {})
            general = dict(technical.get("general") or {})
            general["duration_seconds"] = round(
                (int(span["end"]) - int(span["start"])) / 1_000_000_000, 3
            )
            technical["general"] = general
            rendition["technical"] = technical
    body = snapshot.body(
        provider=PROVIDER,
        source_ref=derived_source_id,
        store=host,
        endpoint=endpoint,
        refresh_interval_seconds=REFRESH_INTERVAL_SECONDS,
    )
    body["renditions"] = renditions[:1]
    body["playing_external_id"] = root_flow_id
    return body


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = inputs.data if isinstance(inputs.data, dict) else {}
    connector_id = str(data.get("connector_id") or "")
    source_asset_id = str(data.get("source_asset_id") or "")
    if not (connector_id and source_asset_id):
        raise NodePermanentError(
            "derived-source-attach reads derived-source-write's output: wire it after that node"
        )
    covered = [a for a in data.get("assets") or [] if isinstance(a, dict) and a.get("covered")]
    attached: list[dict[str, Any]] = []
    if covered:
        try:
            platform = Platform(ctx.http, get_base_url(), connector_id=connector_id)
        except (RuntimeError, PlatformCallError) as exc:
            raise NodePermanentError(f"this node cannot reach the platform API: {exc}") from None
        try:
            store = open_store(
                platform, platform.get_connector(), write=False, register=_register_secret
            )
        except StoreAccessError as exc:
            raise NodePermanentError(f"{exc.code}: {exc.message}") from None
        except PlatformCallError as exc:
            _raise(exc, "the connector's read integration could not be used")
        for item in covered:
            attached.append(_attach(platform, store, item, source_asset_id=source_asset_id))
    ctx.logger.info(
        "derived-source-attach: done",
        extra={"connector_id": connector_id, "attached": len(attached)},
    )
    return NodeOutput(
        data={
            "connector_id": connector_id,
            "source_asset_id": source_asset_id,
            "attached": attached,
        }
    )


def _attach(platform: Platform, store: Any, item: dict[str, Any], *, source_asset_id: str) -> dict:
    asset_id = str(item.get("asset_id") or "")
    source_id = str(item.get("derived_source_id") or "").lower()
    root_flow_id = str(item.get("root_flow_id") or "")
    rng = item.get("range") or {}
    if not (asset_id and source_id and root_flow_id and item.get("rule_id")):
        raise NodePermanentError("derived-source-write's output names no derived Source")
    location = {
        "provider": "source",
        "uri": f"source://{store.host}/{source_id}",
        "locator": {"sourceRef": source_id, "endpoint": store.endpoint, "flowId": root_flow_id},
    }
    try:
        answered, decision = platform.register_derived(
            source_asset_id=source_asset_id,
            rule_id=str(item["rule_id"]),
            method=str(item.get("method") or "interval"),
            start=str(rng.get("start")),
            end=str(rng.get("end")),
            origin_external_id=str(item.get("origin_external_id") or "") or None,
            storage_location=location,
        )
    except PlatformCallError as exc:
        _raise(exc, f"derived asset {asset_id}'s own source could not be attached")
    if answered != asset_id:
        raise NodePermanentError(
            f"the attach answered asset {answered}, not the derived asset {asset_id}"
        )
    try:
        body = renditions_body(
            store.client,
            derived_source_id=source_id,
            root_flow_id=root_flow_id,
            host=store.host,
            endpoint=store.endpoint,
        )
    except SnapshotError as exc:
        raise NodeTransientError(
            f"the derived Source could not be read whole: {exc.code}"
        ) from None
    except (NodeTransientError, NodePermanentError):
        raise
    except Exception as exc:  # noqa: BLE001 — classified, never swallowed
        failure = store_failure(exc)
        if failure is None:
            raise
        error = NodeTransientError if failure.retryable else NodePermanentError
        raise error(f"{failure.code}: {failure.message}") from None
    try:
        written = platform.put_source_renditions(asset_id, body)
    except PlatformCallError as exc:
        _raise(exc, f"derived asset {asset_id}'s rendition could not be written")
    return {
        "asset_id": asset_id,
        "derived_source_id": source_id,
        "decision": decision,
        "changed": bool(written.get("changed")),
    }


__all__ = ["handler", "renditions_body"]
