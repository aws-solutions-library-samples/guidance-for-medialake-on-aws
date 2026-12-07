"""Plan a timeline into bounded windows — the general fan-out planner.

Emits ``items``, the plain list ``map-items`` fans out over, so any stage that cannot process
a whole asset in one invocation can be split without stage-specific chunking logic.

## The measured reason this exists

A Lambda wall is 900 seconds. This deployment's ASR runs at a real-time factor of 1.121, so
one invocation fits ~803 seconds of audio — and assets are routinely longer than 13 minutes.
Every stage with that shape needs the same three steps (split, process, merge) and the SPLIT
has nothing stage-specific in it.

Media2Cloud V6 reaches the same conclusion twice over: ``StateFixedChunkingForVAD`` divides
by duration at 720 s, and ``StateDynamicChunkingBySpeechTurns`` groups speech turns at 360 s.
Two chunkers that differ only in how they pick boundaries — which is exactly this node's two
modes.

## Choosing a mode is a correctness decision, not a preference

``fixed`` cuts arithmetically, so a boundary can land inside anything. Use it when the
consumer is position-independent. ``regions`` groups whole units and never splits one — use it
when a partial unit produces a *plausible wrong answer* rather than an error, which is true of
every decoder: hand one half an utterance and it returns fluent text for the half it heard.

"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import windows as win  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

log = logging.getLogger(__name__)

__all__ = ["handler", "resolve_duration", "resolve_regions"]

JOURNAL_PLANNED = "TIME_WINDOWS_PLANNED"


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def resolve_duration(config: dict[str, Any], data: dict[str, Any]) -> float | None:
    """The timeline's length, from config first then the upstream payload."""
    for source in (
        config.get("durationSeconds"),
        _resolve(data, str(config.get("durationPath") or "duration_seconds")),
    ):
        if source in (None, ""):
            continue
        try:
            value = float(source)
        except (TypeError, ValueError) as exc:
            raise NodeContractError(f"duration must be a number: {exc}") from exc
        if value > 0:
            return value
    return None


def resolve_regions(config: dict[str, Any], data: dict[str, Any]) -> Any:
    """The regions to group, as a whole-value reference or a dotted path."""
    configured = config.get("regions")
    if isinstance(configured, list):
        return configured
    if isinstance(configured, str) and "{{" in configured:
        raise NodeContractError(
            f"the 'regions' reference {configured!r} did not resolve — the referenced "
            "upstream output was not present. Planning windows from an unresolved "
            "reference would silently produce one window covering nothing."
        )
    return _resolve(data, str(config.get("regionsPath") or "regions"))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = dict(ctx.config or {})
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    mode = str(config.get("mode") or win.MODE_REGIONS).strip().lower()
    if mode not in win.MODES:
        raise NodeContractError(
            f"mode {mode!r} is not a planning mode; expected one of {list(win.MODES)}. "
            f"{win.MODE_FIXED!r} cuts arithmetically and can split a unit; "
            f"{win.MODE_REGIONS!r} groups whole units and never does. An unknown value is "
            "refused rather than defaulted, because the wrong one produces plausible "
            "wrong answers instead of an error."
        )

    try:
        window_sec = float(config.get("windowSeconds") or 0.0)
        overlap_sec = float(config.get("overlapSeconds") or 0.0)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"windowSeconds/overlapSeconds must be numbers: {exc}") from exc

    try:
        if mode == win.MODE_FIXED:
            duration = resolve_duration(config, data)
            if duration is None:
                raise NodeContractError(
                    "mode 'fixed' needs a positive duration. Set durationSeconds, or point "
                    "durationPath at an upstream field carrying one. Planning from an "
                    "unknown duration would emit a single window covering nothing."
                )
            items = win.plan_fixed(duration, window_sec=window_sec, overlap_sec=overlap_sec)
            total = duration
            source = "duration"
        else:
            raw = resolve_regions(config, data)
            if raw is None:
                raise NodeContractError(
                    "mode 'regions' needs a region list. Set regions, or point regionsPath "
                    f"at an upstream field carrying one (looked in {sorted(data)})."
                )
            regions = win.normalize_regions(raw)
            items = win.plan_regions(
                regions,
                window_sec=window_sec,
                split_oversized=bool(config.get("splitOversized", False)),
                overlap_sec=overlap_sec,
            )
            total = max((r["end"] for r in regions), default=0.0)
            source = "regions"
    except win.WindowPlanError as exc:
        raise NodeContractError(str(exc)) from exc

    oversized = [i["index"] for i in items if i["extent_sec"] > window_sec]
    seamed = [i["index"] for i in items if i.get("has_split_seam")]

    log.info(
        JOURNAL_PLANNED,
        extra={
            "journal_event": JOURNAL_PLANNED,
            "mode": mode,
            "window_seconds": window_sec,
            "overlap_seconds": overlap_sec,
            "window_count": len(items),
            "timeline_seconds": round(total, 3),
            "source": source,
            # A window over budget is legitimate in `regions` mode — a single region longer
            # than the budget cannot be split — but it is the thing that will hit the
            # consumer's own limit, so it is named rather than left to be discovered there.
            "oversized_windows": oversized,
            # Windows carrying a mid-content boundary, because `splitOversized` was set and
            # a region exceeded the budget. Never silent: the seam is the cost the caller
            # accepted to get a decodable plan, and a reviewer must be able to see it.
            "seamed_windows": seamed,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # `items` is the name `map-items` reads by default, so the two compose with no
            # configuration between them.
            "items": items,
            "window_count": len(items),
            "window_seconds": window_sec,
            "mode": mode,
            "timeline_seconds": round(total, 6),
            "oversized_windows": oversized,
            "seamed_windows": seamed,
            # Passed through so a windowed stage keeps the asset identity it was given
            # without the template having to re-thread it.
            "asset_id": data.get("asset_id"),
            "audio_uri": data.get("audio_uri") or data.get("audio_s3_uri"),
        }
    )
