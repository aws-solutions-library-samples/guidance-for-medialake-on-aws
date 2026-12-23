"""live-source-availability 1.0.1: media left the store, and the timelines say so
(live-source).

The TAMS Webhook Pipeline's ``availability`` branch, on ``TamsFlowSegmentsDeleted`` with
``available_from_moved``. It reads nothing from the store: the event carries the latest
available start over the playing flows.

1. Writes the event's ``available_from`` as ``availableFrom`` on the source timeline (the
   route only moves it later and clamps it to the head), by ``live-source-timeline``'s
   rules: a ``409 MEDIA_TIMELINE_CONFLICT`` for an older event is a no-op.
2. The derived ranges ``[old, new)`` meets, where ``old`` is the timeline's stored
   ``availableFrom`` before this write (so the steps of a superseded event are covered)
   and ``new`` the event's; nothing when ``new <= old``. Only ranges inside each rule's
   registered span (``derivedRanges`` of the source asset's read) are touched, so no
   range nobody registered is minted; each one's asset id is the ``no_op`` answer of
   ``POST /assets`` ``derivedFrom``.
3. A derived asset with its own store Source attached (its read has ``sourceRenditions``)
   is skipped: its own Source holds the media. The others get ``availableFrom`` on their
   timeline.
"""

from __future__ import annotations

from typing import Any, NoReturn

from medialake_node_core.service_urls import get_base_url
from shared_utilities.live_sources.derivation import (
    RuleError,
    derived_timeline,
    ranges_meeting,
    rules_from,
)
from shared_utilities.tams.nodes import Platform, PlatformCallError, ns, optional_ns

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

CONFLICT = "MEDIA_TIMELINE_CONFLICT"


def _raise(exc: PlatformCallError, what: str) -> NoReturn:
    message = f"{what}: {exc.status} {exc.code} {exc.message}"
    if exc.retryable:
        raise NodeTransientError(message) from None
    raise NodePermanentError(message) from None


def _required(params: dict[str, Any], name: str) -> str:
    value = str(params.get(name) or "").strip()
    if not value:
        raise NodePermanentError(f"the trigger declares no {name} in its event_params")
    return value


def _write(platform: Platform, asset_id: str, body: dict[str, Any]) -> bool:
    """Write one timeline; ``False`` when the route refused an older event's write."""
    try:
        platform.put_media_timeline(asset_id, body)
    except PlatformCallError as exc:
        if exc.status == 409 and exc.code == CONFLICT:
            return False
        if exc.status == 409:
            raise NodeTransientError(f"asset {asset_id}'s timeline kept changing") from None
        _raise(exc, f"asset {asset_id}'s timeline could not be written")
    return True


def _spans(asset: dict[str, Any]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for item in asset.get("derivedRanges") or []:
        if not isinstance(item, dict) or not item.get("ruleId"):
            continue
        try:
            out[str(item["ruleId"])] = (
                ns(item.get("from"), "from"),
                ns(item.get("until"), "until"),
            )
        except ValueError:
            continue
    return out


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = inputs.data if isinstance(inputs.data, dict) else {}
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    connector_id = _required(params, "connector_id")
    source_ref = _required(params, "source_ref")
    asset_id = _required(params, "asset_id")
    try:
        new = ns(params.get("available_from"), "available_from")
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from None
    try:
        platform = Platform(ctx.http, get_base_url(), connector_id=connector_id)
    except (RuntimeError, PlatformCallError) as exc:
        raise NodePermanentError(f"this node cannot reach the platform API: {exc}") from None
    try:
        asset = platform.get_asset(asset_id)
        source = platform.watched_source(source_ref)
    except PlatformCallError as exc:
        _raise(exc, "the source asset or its watched source could not be read")
    timeline = asset.get("mediaTimeline") if isinstance(asset.get("mediaTimeline"), dict) else None
    if timeline is None:
        raise NodeTransientError("the source asset has no timeline yet; the media event writes it")
    start = ns(timeline.get("start"), "mediaTimeline.start")
    head = ns(timeline.get("head"), "mediaTimeline.head")
    end = optional_ns(timeline.get("end"), "mediaTimeline.end")
    old = optional_ns(timeline.get("availableFrom"), "mediaTimeline.availableFrom") or start

    body: dict[str, Any] = {
        "start": str(start),
        "head": str(head),
        "end": None if end is None else str(end),
        "availableFrom": str(new),
    }
    written = _write(platform, asset_id, body)
    touched: list[dict[str, Any]] = []
    if new > old:
        config = source.get("config") if isinstance(source.get("config"), dict) else {}
        try:
            clock = source.get("clock") if isinstance(source.get("clock"), dict) else None
            rules = rules_from(config, clock=clock)
        except RuleError as exc:
            raise NodePermanentError(f"SOURCE_CONFIG_INVALID: {exc}") from None
        spans = _spans(asset)
        for item in ranges_meeting(rules, start=old, end=new - 1):
            span = spans.get(item.rule.rule_id)
            if span is None or not span[0] <= item.start < span[1]:
                continue
            touched.append(
                _derived(
                    platform,
                    item,
                    source_asset_id=asset_id,
                    start=start,
                    head=head,
                    end=end,
                    new=new,
                )
            )
    ctx.logger.info(
        "live-source-availability: done",
        extra={"asset_id": asset_id, "connector_id": connector_id, "derived": len(touched)},
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "connector_id": connector_id,
            "available_from": str(new),
            "previous_available_from": str(old),
            "written": written,
            **({} if written else {"skipped": "older_event"}),
            "derived": touched,
        }
    )


def _derived(
    platform: Platform,
    item: Any,
    *,
    source_asset_id: str,
    start: int,
    head: int,
    end: int | None,
    new: int,
) -> dict[str, Any]:
    try:
        derived_id, _ = platform.register_derived(
            source_asset_id=source_asset_id,
            rule_id=item.rule.rule_id,
            method=item.rule.method,
            start=item.start,
            end=item.end,
        )
        derived = platform.get_asset(derived_id)
    except PlatformCallError as exc:
        _raise(exc, "a registered derived asset could not be read")
    if derived.get("sourceRenditions"):
        return {"asset_id": derived_id, "skipped": "own_source"}
    shape = derived_timeline(
        item, source_start=start, head=head, source_end=end, available_from=new
    )
    if shape is None:
        return {"asset_id": derived_id, "skipped": "no_media"}
    written = _write(
        platform,
        derived_id,
        {
            "start": shape["start"],
            "head": shape["head"],
            "end": shape["end"],
            "availableFrom": shape["available_from"],
        },
    )
    return {
        "asset_id": derived_id,
        "available_from": shape["available_from"],
        **({} if written else {"skipped": "older_event"}),
    }


__all__ = ["handler"]
