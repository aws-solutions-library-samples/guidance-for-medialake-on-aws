"""``face-plan`` — build the frame manifest and the probe plan.

The whole media-processing dependency the external stack carried reduces to this node.
``prepare_media_processing`` there asked a child state machine for one thing — JPEG
frames at an interval, fit inside 1920x1080, named ``frame_{n:07d}.jpg`` — and
``prepare_probe_iterators`` then consumed a ``frame_manifest.json``. Media Lake's
``mediaconvert-submit`` already produces exactly that ladder entry, so **nothing needs
importing for frames**: this node lists the prefix and builds the manifest itself.

What it produces:

* the ``frames`` **artifact** — one row per sampled frame (index, key, timestamp), so
  every later stage refers to frames by index rather than re-listing S3 and hoping the
  ordering matched;
* ``windows`` — chunk descriptors for ``map-items``. Chunking is by **window**, not by
  frame, and that is a hard requirement rather than a tuning choice: a two-hour
  programme at 1 fps is 7,200 frames, which blows the Map ceiling as individual items
  and is about 24 windows.

**The dense-skip predicate.** When a ``shots`` lane is available the plan keeps only
the first few frames of each shot, because a shot's opening frames are where a new face
enters. Without shots data every frame is kept — skipping on no information trades
recall for cost without knowing the rate. Skipped frames are packed *out* of the
windows rather than left as holes, or the saving would be spent on half-empty grids.

Profile ``API``: this is one ``ListObjectsV2`` walk and some arithmetic. It runs once
per asset and holds nothing open.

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
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import write_artifact  # noqa: E402
from node_middleware.faces import (  # noqa: E402
    DEFAULT_FRAME_INTERVAL_SEC,
    GRID_MAX_CELLS,
    MAX_FRAME_INTERVAL_SEC,
    MIN_FRAME_INTERVAL_SEC,
    config_int,
    config_number,
    plan_probe_windows,
    should_skip_dense_frames,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_PLAN_BUILT = "FACE_PLAN_BUILT"

#: Frame keys MediaConvert writes. The index is what every later stage joins on, so it
#: is parsed out rather than inferred from listing order: S3 returns lexicographic
#: order, which agrees with numeric order only while the zero-padding holds, and a
#: silently mis-ordered manifest would attribute every crop to the wrong second.
_FRAME_PATTERN = re.compile(r"(\d{4,})\.(?:jpg|jpeg|png)$", re.IGNORECASE)

#: Listing cap. A frame per second for eight hours is 28,800 — beyond that the asset is
#: not something a single planning invocation should be quietly accepting.
MAX_FRAMES = 40_000


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """List the frame prefix, write the ``frames`` artifact, and plan the windows.

    Returns:
        NodeOutput with ``frames`` (the artifact reference block), ``windows`` (the
        ``map-items`` payload), ``frame_count``, ``window_count`` and
        ``skipped_frames``.

    Raises:
        ValueError: on a missing asset id, an unresolvable frame prefix, an
            out-of-range frame interval, no frames found, or more than
            :data:`MAX_FRAMES`.
    """
    log = ctx.logger or logger
    config = ctx.config
    data = inputs.data or {}

    asset_id = _resolve_asset_id(config, data)
    interval = _resolve_interval(config)

    explicit = _resolve_explicit_frames(ctx, config)
    if explicit is not None:
        bucket, prefix = explicit[0], ""
        frames = _frames_from_keys(explicit[1], interval)
    else:
        bucket, prefix = _resolve_frame_prefix(ctx, config, data)
        frames = _list_frames(ctx, bucket, prefix, interval)
    if not frames:
        raise ValueError(
            f"no frames found under s3://{bucket}/{prefix}. The upstream "
            "mediaconvert-submit step must include a frame_sequence output, and a job "
            "whose ONLY outputs are frame captures is rejected by MediaConvert — it "
            "needs a throwaway carrier video output."
        )
    if len(frames) > MAX_FRAMES:
        raise ValueError(
            f"{len(frames)} frames under s3://{bucket}/{prefix} exceeds the "
            f"{MAX_FRAMES} planning cap; raise the frame interval or shorten the "
            "processed range"
        )

    shot_boundaries = _resolve_shot_boundaries(config, data)
    keep_per_shot = config_int(config, "keepFramesPerShot", 3, minimum=1)
    skipped = (
        [
            row["frame_index"]
            for row in frames
            if should_skip_dense_frames(
                row["frame_index"],
                shot_boundaries=shot_boundaries,
                keep_per_shot=keep_per_shot,
            )
        ]
        if shot_boundaries
        else []
    )

    frames_per_window = config_int(config, "framesPerWindow", GRID_MAX_CELLS, minimum=1)
    if frames_per_window > GRID_MAX_CELLS:
        raise ValueError(
            f"framesPerWindow {frames_per_window} exceeds the {GRID_MAX_CELLS}-cell "
            "grid bound: DetectFaces returns at most the 100 largest faces "
            "per image, so a denser grid loses faces in crowded windows with no error"
        )

    # Planning by POSITION in the kept list, then translating back to real frame
    # indices — plan_probe_windows works on a dense range, and the frame indices in a
    # MediaConvert output are not guaranteed dense (a dropped frame leaves a hole).
    index_by_position = [row["frame_index"] for row in frames]
    skipped_positions = {
        position
        for position, frame_index in enumerate(index_by_position)
        if frame_index in set(skipped)
    }
    planned = plan_probe_windows(
        len(frames),
        frames_per_window=frames_per_window,
        skip_frames=skipped_positions,
    )

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="frames",
        items=frames,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
    )

    windows = [
        {
            "window_index": window.index,
            "asset_id": asset_id,
            "frames_artifact": reference.to_payload()["artifact"],
            "frame_indices": [
                index_by_position[position] for position in window.frame_indices
            ],
            "frame_keys": [
                frames[position]["key"] for position in window.frame_indices
            ],
            "bucket": bucket,
            "frame_interval_sec": interval,
        }
        for window in planned
    ]

    log.info(
        JOURNAL_PLAN_BUILT,
        extra={
            "journal_event": JOURNAL_PLAN_BUILT,
            "asset_id": asset_id,
            "frame_count": len(frames),
            "window_count": len(windows),
            "skipped_frames": len(skipped),
            "frames_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "frames": reference.to_payload()["artifact"],
            "windows": windows,
            "frame_count": len(frames),
            "window_count": len(windows),
            "skipped_frames": len(skipped),
            "frame_interval_sec": interval,
        }
    )


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId")
    if not asset_id:
        detail = data.get("detail") or {}
        asset_id = detail.get("asset_id") or data.get("asset_id")
    if not asset_id:
        raise ValueError(
            "Missing asset_id: provide 'assetId' in config, or ensure "
            "inputs.data.detail.asset_id or inputs.data.asset_id is present."
        )
    return str(asset_id)


def _resolve_explicit_frames(
    ctx: NodeContext, config: dict[str, Any]
) -> tuple[str, list[str]] | None:
    """``(bucket, keys)`` when the caller named the frames outright, else None.

    The single-still case, and the only way to express it. A photograph is a one-frame
    timeline, but there is no frame *sequence* to list and its key does not carry a
    frame number, so the listing path below cannot see it at all: ``_FRAME_PATTERN``
    requires four digits before the extension, which ``portrait.jpg`` does not have.
    Naming the objects in order is therefore not a shortcut around the listing — it is
    the only expression of a frame set S3 cannot be asked to enumerate.

    Order is the caller's, and it is taken literally: timestamps come from ordinal
    position, exactly as they do for a listed sequence.

    One bucket, because a window descriptor carries one bucket and ``face-detect``
    reads every frame in a window from it. Mixing buckets would produce a window whose
    keys are half unreadable, with no error until the detect step.
    """
    raw = config.get("frameUris")
    if not raw:
        return None
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(raw, list):
        raise ValueError(
            f"frameUris must be a list of s3:// URIs, got {type(raw).__name__}"
        )

    bucket = ""
    keys: list[str] = []
    for entry in raw:
        uri = str(entry).strip()
        if not uri:
            continue
        if uri.startswith("s3://"):
            entry_bucket, _, key = uri[5:].partition("/")
        else:
            entry_bucket, key = ctx.data_bucket, uri
        if not entry_bucket or not key:
            raise ValueError(
                f"frameUris entry {uri!r} is not a complete s3://bucket/key URI"
            )
        if bucket and entry_bucket != bucket:
            raise ValueError(
                f"frameUris spans two buckets ({bucket} and {entry_bucket}); a probe "
                "window carries one bucket, so half of its frames would be unreadable "
                "at the detect step with no error here"
            )
        bucket = entry_bucket
        keys.append(key)

    if not keys:
        raise ValueError("frameUris is present but names no frames")
    if len(keys) != len(set(keys)):
        raise ValueError(
            "frameUris repeats a key; the same picture at two timestamps would be "
            "tracked as a person who reappeared"
        )
    return bucket, keys


def _frames_from_keys(keys: list[str], interval: float) -> list[dict[str, Any]]:
    """One row per named key, indexed and timestamped by position.

    ``size_bytes`` is 0 rather than a ``HeadObject`` per frame: nothing downstream
    reads it, and the listing path only carries it because a listing already returns it.
    """
    return [
        {
            "frame_index": position,
            "key": key,
            "size_bytes": 0,
            "timestamp_ms": int(round(position * interval * 1000)),
        }
        for position, key in enumerate(keys)
    ]


def _resolve_frame_prefix(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]
) -> tuple[str, str]:
    """Bucket and key prefix holding the JPEG frame sequence.

    Accepts, in order: an explicit ``framesPrefix`` (an ``s3://`` URI), an upstream
    ``frames_prefix`` / ``framesPrefix`` string, or an upstream ``frame_manifest`` —
    the shape the platform's own frame producer actually emits.

    The ``frame_manifest`` case is what makes this node wireable to
    ``mediaconvert-proxy-finalize`` at all: that node reports the frames as a list of
    per-frame ``s3_uri`` entries and publishes no prefix field, so without this branch
    every shipped frame producer would need a prefix invented for it in the template.
    The prefix is derived from the first entry and every other entry must fall under
    it — a manifest spanning prefixes would list one of them and silently plan a
    shorter timeline.

    No default: guessing a prefix would list something, find no frames, and report an
    empty asset.
    """
    raw = (
        config.get("framesPrefix")
        or data.get("frames_prefix")
        or data.get("framesPrefix")
    )
    if not raw:
        return _prefix_from_frame_manifest(data)
    uri = str(raw)
    if uri.startswith("s3://"):
        without = uri[5:]
        bucket, _, prefix = without.partition("/")
    else:
        bucket, prefix = ctx.data_bucket, uri
    if not bucket:
        raise ValueError(f"framesPrefix {uri!r} carries no bucket")
    return bucket, prefix.rstrip("/") + "/" if prefix else ""


def _prefix_from_frame_manifest(data: dict[str, Any]) -> tuple[str, str]:
    """The common prefix of an upstream ``frame_manifest``'s frame URIs."""
    manifest = data.get("frame_manifest")
    entries = manifest.get("frames") if isinstance(manifest, dict) else None
    uris = [
        str(entry.get("s3_uri") or "")
        for entry in entries or []
        if isinstance(entry, dict) and entry.get("s3_uri")
    ]
    if not uris:
        raise ValueError(
            "Missing frame prefix: provide 'framesPrefix' (an s3:// URI to the "
            "frame-sequence output directory) or 'frameUris' (explicit frames, for a "
            "single still), or wire this node's input to a step that outputs a "
            "frame_manifest — mediaconvert-proxy-finalize does."
        )

    first = uris[0]
    if not first.startswith("s3://"):
        raise ValueError(f"frame_manifest entry {first!r} is not an s3:// URI")
    bucket, _, key = first[5:].partition("/")
    prefix = key.rsplit("/", 1)[0] + "/" if "/" in key else ""
    if not bucket:
        raise ValueError(f"frame_manifest entry {first!r} carries no bucket")

    for uri in uris:
        expected = f"s3://{bucket}/{prefix}"
        if not uri.startswith(expected):
            raise ValueError(
                f"frame_manifest frames span more than one prefix ({uri!r} is outside "
                f"{expected!r}); a single prefix is listed, so the others would be "
                "planned out of the timeline with no error"
            )
    return bucket, prefix


def _resolve_interval(config: dict[str, Any]) -> float:
    interval = config_number(config, "frameIntervalSec", DEFAULT_FRAME_INTERVAL_SEC)
    if not MIN_FRAME_INTERVAL_SEC <= interval <= MAX_FRAME_INTERVAL_SEC:
        raise ValueError(
            f"frameIntervalSec {interval} is outside "
            f"[{MIN_FRAME_INTERVAL_SEC}, {MAX_FRAME_INTERVAL_SEC}]. Note that the "
            "managed mediaconvert-submit frame_sequence output takes an INTEGER "
            "interval_seconds with a minimum of 1, so anything below 1 has to come "
            "from ffmpeg extraction instead."
        )
    return interval


def _list_frames(
    ctx: NodeContext, bucket: str, prefix: str, interval: float
) -> list[dict[str, Any]]:
    """One row per frame, ordered by the index parsed out of the key.

    Ordered by the PARSED index rather than by listing order. S3 returns
    lexicographic order, which agrees with numeric order only while the zero-padding
    holds — and a manifest whose ordering silently disagreed with the timeline would
    attribute every crop to the wrong second of video.
    """
    client = ctx.s3.client
    rows: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        request: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
        if token:
            request["ContinuationToken"] = token
        response = client.list_objects_v2(**request)
        for item in response.get("Contents") or []:
            key = str(item.get("Key") or "")
            match = _FRAME_PATTERN.search(key)
            if not match:
                continue
            frame_number = int(match.group(1))
            rows.append(
                {
                    "frame_index": frame_number,
                    "key": key,
                    "size_bytes": int(item.get("Size") or 0),
                }
            )
        if not response.get("IsTruncated"):
            break
        token = response.get("NextContinuationToken")
        if not token:
            break

    rows.sort(key=lambda row: row["frame_index"])
    # MediaConvert numbers frame captures from 1. Timestamps are derived from the
    # ORDINAL position rather than from the parsed number so a gap in the sequence
    # does not shift every subsequent timestamp.
    for position, row in enumerate(rows):
        row["timestamp_ms"] = int(round(position * interval * 1000))
    return rows


def _resolve_shot_boundaries(config: dict[str, Any], data: dict[str, Any]) -> list[int]:
    """Shot-start frame indices, when a ``shots`` lane is available.

    Absent by default. The dense-skip predicate is only ever applied with real shot
    data, because skipping on no information trades recall for cost without knowing
    the rate.
    """
    raw = config.get("shotBoundaries") or data.get("shot_boundaries") or []
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    boundaries: list[int] = []
    for value in raw:
        try:
            boundaries.append(int(value))
        except (TypeError, ValueError):
            raise ValueError(
                f"shotBoundaries carries a non-integer frame index {value!r}"
            ) from None
    return sorted(set(boundaries))
