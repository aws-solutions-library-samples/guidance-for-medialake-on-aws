"""write-edl 1.0.0: a clip list, written as a CMX3600 edit decision list.

Takes clips (what ``build-clip-list`` emits: a name, a range on the source in
milliseconds, and where known the source's start timecode, reel and file) and writes one
event per clip, laid end to end from the record start. The list is saved under this
node's execution prefix and its ``uri`` is the output; nothing is registered as an asset.

Nothing is guessed: a clip with no name or an empty range, a source timecode that is not
one at the list's frame rate, and a list past 999 events all fail the step with the clip
named, rather than writing a list an edit system would conform wrongly.
"""

from __future__ import annotations

import logging
import os
import re
import sys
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

from cmx3600_write import (  # noqa: E402
    FRAME_RATES,
    TRACKS,
    EdlClip,
    EdlWriteError,
    render_edl,
)
from medialake_node_core.errors import NodeContractError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

DEFAULT_CLIPS_PATH = "clips"
DEFAULT_RECORD_START = "01:00:00:00"
#: The list's text rides in the output only while it is small; the file is always written.
MAX_INLINE_BYTES = 32_000


def _text(value: Any) -> str:
    """A config value that was actually set: not blank, not an unresolved template."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = format(value, "g")
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return "" if "{{" in text else text


def _walk(data: Any, path: str) -> Any:
    node = data
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _clips(config: dict[str, Any], data: Any) -> list[Any]:
    """The clips to write: the ``clips`` parameter, else the list at ``clipsSourcePath``."""
    raw = config.get("clips")
    source = "'clips'"
    if raw in (None, "", [], {}):
        path = _text(config.get("clipsSourcePath")) or DEFAULT_CLIPS_PATH
        raw = _walk(data, path)
        source = f"'clipsSourcePath' ({path})"
    if raw in (None, "", [], {}):
        raise NodeContractError(f"No clips: {source} resolved to nothing.")
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        raise NodeContractError(f"Clips must be a list, got {type(raw).__name__} from {source}.")
    return raw


def _ms(row: dict[str, Any], key: str, number: int) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NodeContractError(f"Clip {number} has no {key} (a number of milliseconds).")
    return round(value)


def _clip(row: Any, number: int) -> EdlClip:
    if not isinstance(row, dict):
        raise NodeContractError(f"Clip {number} must be an object, got {type(row).__name__}.")
    name = row.get("name") or row.get("asset_id") or row.get("assetId")
    return EdlClip(
        name=str(name or ""),
        source_start_ms=_ms(row, "source_start_ms", number),
        source_end_ms=_ms(row, "source_end_ms", number),
        source_timecode=str(row["source_timecode"]) if row.get("source_timecode") else None,
        reel=str(row["reel"]) if row.get("reel") else None,
        source_file=str(row["source_file"]) if row.get("source_file") else None,
    )


def _file_name(title: str) -> str:
    """A safe file name for the list, from its title."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", title).strip("-.")[:80]
    return f"{slug or 'cut'}.edl"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})

    frame_rate = _text(config.get("frameRate")) or "24"
    if frame_rate not in FRAME_RATES:
        raise NodeContractError(f"frameRate {frame_rate!r} is not one of {', '.join(FRAME_RATES)}")
    track = _text(config.get("track")) or "V"
    if track not in TRACKS:
        raise NodeContractError(f"track {track!r} is not one of {', '.join(TRACKS)}")
    title = _text(config.get("title")) or "Untitled"
    record_start = _text(config.get("recordStart")) or DEFAULT_RECORD_START
    drop_frame = config.get("dropFrame") is True

    clips = [_clip(row, number) for number, row in enumerate(_clips(config, inputs.data), 1)]
    try:
        text, facts = render_edl(
            clips,
            title=title,
            frame_rate=frame_rate,
            drop_frame=drop_frame,
            record_start=record_start,
            track=track,
        )
    except EdlWriteError as exc:
        raise NodeContractError(str(exc)) from exc

    body = text.encode("utf-8")
    file_name = _file_name(title)
    uri = ctx.save_artifact(file_name, body, "text/plain; charset=utf-8")
    bucket, _, key = uri[len("s3://") :].partition("/")
    without_timecode = sum(1 for clip in clips if not clip.source_timecode)
    log.info(
        "EDL_WRITE_COMPLETED",
        extra={
            "journal_event": "EDL_WRITE_COMPLETED",
            "events": facts["events"],
            "frame_rate": frame_rate,
            "drop_frame": drop_frame,
            "bytes": len(body),
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "uri": uri,
            "bucket": bucket,
            "key": key,
            "file_name": file_name,
            "title": title,
            "frame_rate": frame_rate,
            "drop_frame": drop_frame,
            "track": track,
            "events": facts["events"],
            "frames": facts["frames"],
            "duration_ms": facts["duration_ms"],
            "record_start": facts["record_start"],
            "record_end": facts["record_end"],
            "clips_without_source_timecode": without_timecode,
            "bytes": len(body),
            "text": text if len(body) <= MAX_INLINE_BYTES else None,
        }
    )
