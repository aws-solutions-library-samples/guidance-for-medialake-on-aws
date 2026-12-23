"""build-clip-list 1.0.0: assets and asset segments, as an ordered list of clips.

Reads items the way the collection nodes do (a collection's items, a lane's rows, asset
ids, references) and turns each asset or timed segment into a clip: what an editor would
call it, which part of its source it is, and where it lands when the clips are laid end to
end. ``write-edl`` writes the result as an edit decision list.

A clip's facts come from the asset, read once per asset:

* its **name** is its ``clip-name`` identifier, else its file name without the extension,
  else its title, else its id;
* its **source file** is its ``filename`` identifier, and its **reel** its ``reel``
  identifier when it carries exactly one;
* a whole asset runs from zero to its **duration**, and a segment is cut to it;
* its **source timecode** is the start timecode its metadata carries, when it carries one.

Nothing is guessed. An entity has no media, a region or a page is not a time range, and a
whole asset whose duration is not known has no end: each is listed under ``skipped`` with
its reason (or fails the step, with On Unusable Item set to fail).
"""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import PurePosixPath
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.assets import duration_seconds_of  # noqa: E402
from medialake_node_core.collections_client import ref_key_of, resolve_items, to_ref  # noqa: E402
from medialake_node_core.errors import NodeContractError  # noqa: E402
from medialake_node_core.refs import (  # noqa: E402
    AssetRef,
    AssetSegmentRef,
    TimeRangeExtent,
    parse_ref,
)
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

ORDERS = ("as_given", "by_asset", "by_name")
ON_UNUSABLE = ("skip", "fail")
DEFAULT_ITEMS_PATH = "items"
DEFAULT_MAX_CLIPS = 999
#: How many skipped items the output lists (the count is always complete).
_MAX_REPORTED = 200

_TIMECODE = re.compile(r"^\d{2}:\d{2}:\d{2}[:;.]\d{2}$")
#: Metadata keys that hold a source's timecode at its first frame: the ``technical.video``
#: block's own field first, then the spellings producers use in their own namespaces.
_TIMECODE_KEYS = (
    "timecodeStart",
    "startTimecode",
    "start_timecode",
    "timecodeFirstFrame",
    "timecode_first_frame",
)
#: The asset document's probed blocks, read before any other namespace.
_VIDEO_NAMESPACE = "technical.video"
_GENERAL_NAMESPACE = "technical.general"
#: The purpose of the representation that is the asset's own file.
_ORIGINAL_PURPOSE = "source/original"
#: Frame numbers a drop-frame count skips at the start of each minute but every tenth.
_DROPPED_PER_MINUTE = {30: 2, 60: 4}


def _subject(ctx: NodeContext) -> str | None:
    """The run's one subject asset, when it has exactly one (the default for a bare range)."""
    subjects = list(getattr(ctx, "subject_asset_ids", None) or [])
    return subjects[0] if len(subjects) == 1 else None


def _first(values: Any) -> str | None:
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _rational_timecode(value: dict[str, Any]) -> str | None:
    """``HH:MM:SS:FF`` for a stored timecode: a frame index (``value``) at a ``rate``.

    That is how a ``timecode`` field holds its value. ``rateNum``/``rateDen`` are the exact
    rate when it is not a whole number, and ``dropFrame`` says the count is written with
    the skipped frame numbers (``;`` before the frames), which only 29.97 and 59.94 have.
    """
    frames, rate = value.get("value"), value.get("rate")
    num, den = value.get("rateNum"), value.get("rateDen")
    if isinstance(num, int) and isinstance(den, int) and num > 0 and den > 0:
        rate = num / den
    if (
        isinstance(frames, bool)
        or not isinstance(frames, (int, float))
        or isinstance(rate, bool)
        or not isinstance(rate, (int, float))
        or frames < 0
        or rate <= 0
    ):
        return None
    fps = round(rate)
    number = round(frames)
    if fps < 1:
        return None
    dropped = _DROPPED_PER_MINUTE.get(fps) if value.get("dropFrame") is True else None
    if dropped:
        # Put back the frame numbers the count skipped.
        per_minute = fps * 60 - dropped
        tens, rest = divmod(number, fps * 600 - dropped * 9)
        number += dropped * 9 * tens
        if rest >= fps * 60:
            number += dropped * ((rest - fps * 60) // per_minute + 1)
    seconds, ff = divmod(number, fps)
    minutes, ss = divmod(seconds, 60)
    hh, mm = divmod(minutes, 60)
    if hh > 23:
        return None
    return f"{hh:02d}:{mm:02d}:{ss:02d}{';' if dropped else ':'}{ff:02d}"


def _timecode_in(block: Any) -> str | None:
    """A start timecode in one metadata block: written out, or stored as a frame index."""
    if not isinstance(block, dict):
        return None
    for key in _TIMECODE_KEYS:
        value = block.get(key)
        if isinstance(value, str) and _TIMECODE.match(value.strip()):
            return value.strip()
        if isinstance(value, dict):
            found = _rational_timecode(value)
            if found:
                return found
    return None


def _source_timecode(metadata: Any) -> str | None:
    """The asset's own timecode at its first frame, when its metadata carries one.

    A namespace is a flat key of the metadata map. The probed blocks first (video, then
    general), then every other namespace in name order, so the answer does not depend on
    the order the service listed them.
    """
    if not isinstance(metadata, dict):
        return None
    probed = (_VIDEO_NAMESPACE, _GENERAL_NAMESPACE)
    for namespace in (*probed, *sorted(n for n in metadata if n not in probed)):
        found = _timecode_in(metadata.get(namespace))
        if found:
            return found
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _original_video(representations: Any) -> dict[str, Any]:
    """The picture block of the asset's original file (its ``technical.video``), or ``{}``.

    ``video`` is one object. A block written before the shared technical shape holds a
    list, whose first entry is the picture.
    """
    for representation in representations if isinstance(representations, list) else []:
        if not isinstance(representation, dict):
            continue
        if _ORIGINAL_PURPOSE not in (representation.get("purposes") or []):
            continue
        technical = representation.get("technical")
        video = technical.get("video") if isinstance(technical, dict) else None
        if isinstance(video, list):
            video = video[0] if video else None
        if isinstance(video, dict):
            return video
    return {}


def _probed_rate(video: dict[str, Any]) -> float | None:
    """A picture block's frame rate: the exact fraction when it has one, else the number."""
    rational = video.get("frameRateRational")
    if isinstance(rational, dict):
        numerator = _number(rational.get("numerator"))
        denominator = _number(rational.get("denominator", 1))
        if numerator and denominator:
            return round(numerator / denominator, 3)
    return _number(video.get("frameRate"))


def _frame_rate(detail: dict[str, Any]) -> float | None:
    """The asset's probed frame rate, when it has one.

    The named ``technical.video`` block's ``frameRate`` first. An asset whose file was
    probed but whose named block is empty still has the rate on its original file.
    """
    metadata = detail.get("metadata")
    video = metadata.get(_VIDEO_NAMESPACE) if isinstance(metadata, dict) else None
    named = _number(video.get("frameRate")) if isinstance(video, dict) else None
    return named or _probed_rate(_original_video(detail.get("representations")))


def _asset_facts(ctx: NodeContext, asset_id: str) -> dict[str, Any]:
    """What a clip of this asset needs, from one detail read and one identifiers read."""
    detail = ctx.assets.get_asset_detail(asset_id)
    identifiers = ctx.assets.get_identifiers(asset_id)
    metadata = detail.get("metadata")
    source_file = _first(identifiers.get("filename"))
    name = _first(identifiers.get("clip-name"))
    if not name and source_file:
        name = PurePosixPath(source_file.replace("\\", "/")).stem or source_file
    if not name:
        title = detail.get("title")
        name = title.strip() if isinstance(title, str) and title.strip() else asset_id
    reels = [r for r in identifiers.get("reel") or [] if isinstance(r, str) and r.strip()]
    duration = duration_seconds_of(detail)
    return {
        "name": name,
        "source_file": source_file,
        # Several reels on one asset do not say which roll this clip is from.
        "reel": reels[0].strip() if len(reels) == 1 else None,
        "duration_ms": round(duration * 1000) if duration else None,
        "source_timecode": _source_timecode(metadata),
        "frame_rate": _frame_rate(detail),
    }


def _range_ms(ref: Any, facts: dict[str, Any], handles_ms: int) -> tuple[int, int] | str:
    """The clip's start and end on its source in milliseconds, or why it has none."""
    duration = facts["duration_ms"]
    if isinstance(ref, AssetRef):
        if not duration:
            return "the asset's duration is not known, so the whole asset has no end"
        return 0, duration
    if not isinstance(ref, AssetSegmentRef) or not isinstance(ref.extent, TimeRangeExtent):
        return "the segment is not a time range"
    start_us, end_us = ref.extent.time_range.microseconds
    start, end = round(start_us / 1000), round(end_us / 1000)
    if duration and start >= duration:
        return f"the segment starts at {start} ms, past the asset's end at {duration} ms"
    start = max(0, start - handles_ms)
    end = end + handles_ms
    if duration:
        end = min(end, duration)
    if end <= start:
        return "the segment has no length"
    return start, end


def _sorted(clips: list[dict[str, Any]], order: str) -> list[dict[str, Any]]:
    if order == "by_asset":
        first_seen: dict[str, int] = {}
        for position, clip in enumerate(clips):
            first_seen.setdefault(clip["asset_id"], position)
        return sorted(clips, key=lambda c: (first_seen[c["asset_id"]], c["source_start_ms"]))
    if order == "by_name":
        return sorted(
            clips, key=lambda c: (c["name"].casefold(), c["asset_id"], c["source_start_ms"])
        )
    return clips


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    order = str(config.get("order") or "as_given")
    if order not in ORDERS:
        raise NodeContractError(f"order must be one of {', '.join(ORDERS)}, not {order!r}")
    on_unusable = str(config.get("onUnusable") or "skip")
    if on_unusable not in ON_UNUSABLE:
        raise NodeContractError(
            f"onUnusable must be one of {', '.join(ON_UNUSABLE)}, not {on_unusable!r}"
        )
    handles_ms = round(float(config.get("handlesSeconds") or 0) * 1000)
    if handles_ms < 0:
        raise NodeContractError("handlesSeconds cannot be negative")
    max_clips = int(config.get("maxClips") or DEFAULT_MAX_CLIPS)
    default_timecode = str(config.get("defaultSourceTimecode") or "").strip()
    if default_timecode and not _TIMECODE.match(default_timecode):
        raise NodeContractError(
            f"defaultSourceTimecode {default_timecode!r} is not a HH:MM:SS:FF timecode"
        )

    if (
        config.get("items") in (None, "", [], {})
        and not str(config.get("itemsSourcePath") or "").strip()
    ):
        config["itemsSourcePath"] = DEFAULT_ITEMS_PATH
    default_asset = _subject(ctx)

    facts_by_asset: dict[str, dict[str, Any]] = {}
    clips: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for entry in resolve_items(config, inputs.data):
        wire = to_ref(entry, default_asset_id=default_asset)
        key = ref_key_of(wire)
        ref = parse_ref(wire)
        if not isinstance(ref, (AssetRef, AssetSegmentRef)):
            skipped.append({"ref_key": key, "reason": "an entity has no media"})
            continue
        if ref.asset_id not in facts_by_asset:
            facts_by_asset[ref.asset_id] = _asset_facts(ctx, ref.asset_id)
        facts = facts_by_asset[ref.asset_id]
        found = _range_ms(ref, facts, handles_ms)
        if isinstance(found, str):
            skipped.append({"ref_key": key, "asset_id": ref.asset_id, "reason": found})
            continue
        start, end = found
        clips.append(
            {
                "asset_id": ref.asset_id,
                "ref_key": key,
                "kind": ref.kind,
                "name": facts["name"],
                "source_file": facts["source_file"],
                "reel": facts["reel"],
                "source_start_ms": start,
                "source_end_ms": end,
                "duration_ms": end - start,
                "source_timecode": facts["source_timecode"] or default_timecode or None,
                "source_timecode_from": (
                    "asset"
                    if facts["source_timecode"]
                    else "default"
                    if default_timecode
                    else "none"
                ),
                "frame_rate": facts["frame_rate"],
            }
        )

    if skipped and on_unusable == "fail":
        first = skipped[0]
        raise NodeContractError(
            f"{len(skipped)} of {len(skipped) + len(clips)} items cannot be clips. "
            f"First: {first['ref_key']}: {first['reason']}."
        )
    if not clips:
        why = f" ({skipped[0]['reason']})" if skipped else ""
        raise NodeContractError(f"None of the items can be a clip{why}.")
    if len(clips) > max_clips:
        raise NodeContractError(
            f"{len(clips)} clips; Max Clips is {max_clips}. Raise it, or list fewer items."
        )

    clips = _sorted(clips, order)
    cursor = 0
    for index, clip in enumerate(clips, start=1):
        clip["index"] = index
        clip["record_start_ms"] = cursor
        cursor += clip["duration_ms"]
        clip["record_end_ms"] = cursor
    asset_ids = list(dict.fromkeys(clip["asset_id"] for clip in clips))
    without_timecode = sum(1 for clip in clips if clip["source_timecode_from"] != "asset")
    log.info(
        "CLIP_LIST_BUILT",
        extra={
            "journal_event": "CLIP_LIST_BUILT",
            "clips": len(clips),
            "skipped": len(skipped),
            "assets": len(asset_ids),
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "clips": clips,
            "asset_ids": asset_ids,
            "count": len(clips),
            "total_duration_ms": cursor,
            "skipped": skipped[:_MAX_REPORTED],
            "summary": {
                "clips": len(clips),
                "skipped": len(skipped),
                "assets": len(asset_ids),
                "without_source_timecode": without_timecode,
            },
        }
    )
