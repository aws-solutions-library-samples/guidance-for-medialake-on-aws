"""edl-parse pipeline node — a cut's sources, from its edit decision list.

Reads a CMX3600 EDL asset (``cmx3600.py``), finds each event's source asset by what the
list calls it — its clip name, then its file name, then its reel, through the Asset
Service's identifier lookup — and makes the cut's ``DERIVED_FROM`` edges from this EDL
exactly the sources it names (``PUT /assets/{cut}/relationship-sets``, producer
``edl:{edl asset id}``): one edge per source, carrying every event that uses it with its
record range on the cut and its source range in the source's own timecode.

What is not found is reported, never guessed: a name no asset carries, or one several
assets share (a reel is a whole camera roll), leaves its event unresolved. Black is not a
source. Re-importing the same list changes nothing; importing a re-cut retires the sources
it dropped.

The cut is ``asset_id`` (config) or the run's single subject; the EDL is ``edl_asset_id``.
"""

from __future__ import annotations

import logging
import os
import sys
from collections import Counter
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

from cmx3600 import (  # noqa: E402
    FRAME_RATES,
    EdlEvent,
    EdlParseError,
    frames_to_ms,
    parse_edl,
    timecode_to_frames,
)
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler", "EdlParseError", "MissingEdlError"]

logger = logging.getLogger(__name__)

SOURCE_ACCEPTS = ("source/original",)
WRITE_MODES = ("write", "dry_run")
DERIVED_FROM = "DERIVED_FROM"
#: An EDL is text; a feature's is well under a megabyte.
DEFAULT_MAX_SOURCE_BYTES = 5_000_000
#: The Asset Service's cap on one producer set (``relationship_sets.MAX_SET_EDGES``).
MAX_SOURCES = 500
#: How many unresolved events the output lists (the count is always complete).
_MAX_REPORTED = 200


class MissingEdlError(ValueError):
    """No EDL to read, or no cut to attach its sources to."""


def _configured(value: Any) -> str | None:
    """A config value that was actually set — not blank, not an unresolved template.

    A number is its plain spelling (an API caller's ``frameRate: 25`` is "25"), so it is
    checked like any other value rather than mistaken for "not set".
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = format(value, "g")
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and "{{" not in text else None


def _cut_asset_id(config: dict[str, Any], ctx: NodeContext) -> str:
    configured = _configured(config.get("asset_id"))
    if configured:
        return configured
    subjects = list(getattr(ctx, "subject_asset_ids", None) or [])
    if len(subjects) == 1:
        return str(subjects[0])
    raise MissingEdlError("No cut: set asset_id, or run on a single video asset.")


def _edl_asset_id(config: dict[str, Any]) -> str:
    configured = _configured(config.get("edl_asset_id"))
    if not configured:
        raise MissingEdlError("No EDL: set edl_asset_id (the run form's EDL asset id).")
    return configured


def _source_uri(ctx: NodeContext, asset_id: str) -> str:
    resolved = ctx.assets.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
    uri = resolved.primary().uri
    if not uri:
        raise MissingEdlError(f"EDL asset {asset_id!r} has no readable source/original.")
    return uri


def _read(ctx: NodeContext, uri: str, max_bytes: int) -> bytes:
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not uri.startswith("s3://") or not bucket or not key:
        raise ValueError(f"Invalid S3 URI: {uri!r}")
    head = ctx.s3.client.head_object(Bucket=bucket, Key=key)
    size = int(head.get("ContentLength") or 0)
    if size > max_bytes:
        raise ValueError(f"The EDL is {size} bytes; the ceiling is {max_bytes}.")
    return ctx.s3.client.get_object(Bucket=bucket, Key=key)["Body"].read()


def _decode(raw: bytes) -> str:
    """EDLs are ASCII in principle and Latin-1 in practice; UTF-8 first, then Latin-1."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _resolve(
    event: EdlEvent, found: dict[str, dict[str, list[str]]], cut_id: str
) -> tuple[str | None, str | None]:
    """The one asset this event's source is, or why there is none."""
    reasons: list[str] = []
    for scope, value in event.lookups():
        ids = [a for a in found.get(scope, {}).get(value, []) if a != cut_id]
        if len(ids) == 1:
            return ids[0], None
        if len(ids) > 1:
            reasons.append(f"{scope} {value!r} names {len(ids)} assets")
    if not reasons:
        reasons.append("no asset carries its clip name, file name or reel")
    return None, "; ".join(reasons)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 — config-driven
    log = ctx.logger or logger
    config = dict(ctx.config or {})

    cut_id = _cut_asset_id(config, ctx)
    edl_id = _edl_asset_id(config)
    if cut_id == edl_id:
        raise MissingEdlError("The EDL and the cut are the same asset; run on the cut.")
    # A run form's optional field the operator left alone arrives as its unresolved
    # ``{{…}}`` reference; that is "not set", so the default applies.
    frame_rate = _configured(config.get("frame_rate")) or "24"
    if frame_rate not in FRAME_RATES:
        raise EdlParseError(f"frame_rate {frame_rate!r} is not one of {', '.join(FRAME_RATES)}")
    mode = _configured(config.get("write_mode")) or "write"
    if mode not in WRITE_MODES:
        raise ValueError(f"write_mode must be one of {', '.join(WRITE_MODES)}, not {mode!r}")
    max_bytes = int(config.get("max_source_bytes") or DEFAULT_MAX_SOURCE_BYTES)

    edl = parse_edl(_decode(_read(ctx, _source_uri(ctx, edl_id), max_bytes)), frame_rate=frame_rate)
    if not edl.events:
        raise EdlParseError("The EDL has no events this reader understands (is it CMX3600?).")
    fps, rate = FRAME_RATES[frame_rate]
    start_tc = _configured(config.get("record_start"))
    record_start = (
        timecode_to_frames(start_tc, fps, drop_frame=edl.drop_frame)
        if start_tc
        else min(e.record_in for e in edl.events)
    )

    # One lookup per scope for every name the list uses, best scope first per event.
    wanted: dict[str, set[str]] = {}
    for event in edl.events:
        if not event.is_black:
            for scope, value in event.lookups():
                wanted.setdefault(scope, set()).add(value)
    found = {
        scope: ctx.assets.lookup_identifiers(scope, sorted(values))
        for scope, values in sorted(wanted.items())
    }

    by_source: dict[str, list[dict[str, Any]]] = {}
    names: dict[str, Counter] = {}
    unresolved: list[dict[str, Any]] = []
    black = skipped = 0
    one_frame = frames_to_ms(1, rate)
    for event in edl.events:
        if event.is_black:
            black += 1
            continue
        if event.record_out <= event.record_in or event.record_in < record_start:
            # The outgoing half of a dissolve pair is zero-length, and an event before the
            # cut's first frame is not on it; neither places a source.
            skipped += 1
            continue
        asset_id, reason = _resolve(event, found, cut_id)
        if asset_id is None:
            unresolved.append(
                {
                    "event": event.number,
                    "line": event.line,
                    "reel": event.reel,
                    "clip_name": event.clip_name,
                    "reason": reason,
                }
            )
            continue
        source_start = frames_to_ms(event.source_in, rate)
        record = {
            "event": event.number,
            "track": event.track,
            "editType": event.edit_type,
            "recordRange": {
                "startMs": frames_to_ms(event.record_in - record_start, rate),
                "endMs": frames_to_ms(event.record_out - record_start, rate),
            },
            # A freeze holds its frame: never an empty source range.
            "sourceRange": {
                "startMs": source_start,
                "endMs": max(frames_to_ms(event.source_out, rate), source_start + one_frame),
            },
        }
        if event.speed is not None:
            record["speed"] = event.speed
        by_source.setdefault(asset_id, []).append(record)
        counter = names.setdefault(asset_id, Counter())
        counter[(event.reel, event.clip_name or "")] += 1

    edges = []
    for asset_id, records in sorted(by_source.items()):
        (reel, clip_name), _ = names[asset_id].most_common(1)[0]
        metadata: dict[str, Any] = {
            "events": sorted(records, key=lambda r: (r["recordRange"]["startMs"], r["track"])),
            "reel": reel,
        }
        if clip_name:
            metadata["clipName"] = clip_name
        edges.append({"targetAssetId": asset_id, "metadata": metadata})
    if len(edges) > MAX_SOURCES:
        raise ValueError(
            f"The EDL names {len(edges)} sources; one set holds at most {MAX_SOURCES}. "
            "Split it (one list per reel or track)."
        )

    written: dict[str, Any] | None = None
    if mode == "write":
        written = ctx.assets.put_relationship_set(
            cut_id, relationship_type=DERIVED_FROM, producer=f"edl:{edl_id}", edges=edges
        )
    resolved = sum(len(records) for records in by_source.values())
    log.info(
        "EDL_PARSE_COMPLETED",
        extra={
            "journal_event": "EDL_PARSE_COMPLETED",
            "asset_id": cut_id,
            "edl_asset_id": edl_id,
            "events": len(edl.events),
            "resolved": resolved,
            "unresolved": len(unresolved),
            "sources": len(edges),
            "write_mode": mode,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "asset_id": cut_id,
            "edl_asset_id": edl_id,
            "title": edl.title,
            "frame_rate": frame_rate,
            "drop_frame": edl.drop_frame,
            "write_mode": mode,
            "summary": {
                "events": len(edl.events),
                "black": black,
                "skipped": skipped,
                "resolved": resolved,
                "unresolved": len(unresolved),
                "sources": len(edges),
                "unread_lines": len(edl.skipped_lines),
            },
            "set": {
                key: int((written or {}).get(key) or 0)
                for key in ("created", "updated", "unchanged", "removed")
            }
            if written is not None
            else None,
            "unresolved": unresolved[:_MAX_REPORTED],
        }
    )
