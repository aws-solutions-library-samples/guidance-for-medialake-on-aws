"""Main handler for the generate-webvtt pipeline node.

Generates a WebVTT track from pipeline artifacts and writes it alongside
them. Version 1.0.0 implements ``track_kind: thumbnails`` — given an
interval-spaced frame image sequence (e.g. the frame-capture output of
``mediaconvert-submit``), it emits a thumbnail track whose cues map time
ranges to frame image URLs, the format video players (e.g. Omakase's
``setThumbnailTrack``) consume for progress-bar scrub previews.

``track_kind`` is the extension point: future kinds (chapters from
segments, metadata cues, ...) are added as new enum options + generator
functions without changing the node's contract.

Design notes:

* **Co-located, relative by default** — the ``.vtt`` is written INTO the
  frames prefix and (in the default ``relative`` url style) references
  frames by their key path relative to that prefix. The track therefore
  stays valid wherever the prefix is copied (transcode working area →
  Derived bucket) and needs no URL signing: the browser resolves frame
  URLs against wherever the VTT itself is served from. The ``absolute``
  style emits raw ``s3://`` URIs for machine consumers (indexing,
  downstream nodes); browsers cannot fetch ``s3://`` URLs, so a
  downstream must rewrite or sign them before playback.
* **Upstream-friendly** — the frame set resolves from an explicit
  ``frames_prefix`` config (literal or ``{{nodes.*.output.*}}`` ref),
  or from the upstream payload: a ``frame_manifest``
  (``mediaconvert-proxy-finalize`` output shape) or a
  ``frames_prefix`` / ``frame_prefix`` string field.

Output contract (``vtt`` handle)::

    {
      "track": {"uri", "bucket", "key", "track_kind", "format",
                 "cue_count", "interval_seconds", "url_style"},
      "component": {"kind": "webvtt", "format": "vtt", "role": <track_kind>,
                     "locations": [{"rootId": <managed root>, "key": <vtt key>}]},
      "frames": {"count", "prefix"}
      "poster": {"uri", "key", "bucket", "component", "components",
                 "frame_index", "seconds"}
    }

The ``poster`` is the frame ``poster_frame_seconds`` into the media (default 3),
not the first frame: a first frame is usually a black or logo slate, while a few
seconds in is representative. It is chosen by the same arithmetic the cues use
(frame *i* covers ``[i * interval, (i + 1) * interval)``), so it is exactly the
frame a player's cue lookup returns for that second. A media shorter than the
requested second yields its last frame; ``0`` restores the first-frame poster.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from typing import Any

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available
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

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
)
from medialake_node_core.locations import StorageRoots, UnknownStorageBucketError  # noqa: E402

__all__ = [
    "EmptyFrameSetError",
    "TrackKindError",
    "build_thumbnail_vtt",
    "format_vtt_timestamp",
    "handler",
]

logger = logging.getLogger(__name__)

# Journal event names
JOURNAL_TRACK_GENERATED = "WEBVTT_TRACK_GENERATED"
JOURNAL_EMPTY_FRAME_SET = "WEBVTT_EMPTY_FRAME_SET"

TRACK_KIND_THUMBNAILS = "thumbnails"
SUPPORTED_TRACK_KINDS = frozenset({TRACK_KIND_THUMBNAILS})

URL_STYLE_RELATIVE = "relative"
URL_STYLE_ABSOLUTE = "absolute"

DEFAULT_INTERVAL_SECONDS = 1.0
#: Seconds into the media of the frame copied out as the asset's poster.
DEFAULT_POSTER_FRAME_SECONDS = 3.0
MAX_POSTER_FRAME_SECONDS = 3600.0
DEFAULT_VTT_FILENAME = "thumbnails.vtt"
VTT_CONTENT_TYPE = "text/vtt"

# Frame images MediaConvert frame capture (and image nodes) produce.
_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")

# ``{{nodes.<instanceOrAlias>.output.<dot.path>}}`` — a reference to an
# upstream node's output field, resolved against ``inputs.data`` (the
# immediate upstream node's output). Mirrors the s3-copy node.
_NODE_OUTPUT_RE = re.compile(r"^\{\{\s*nodes\.[^.]+\.output\.(?P<path>[^}]+?)\s*\}\}$")
# Digit runs in a frame filename, for natural (numeric) ordering of frame keys.
_DIGIT_RUN_RE = re.compile(r"(\d+)")


class TrackKindError(ValueError):
    """Raised when the configured ``track_kind`` is not implemented."""


class EmptyFrameSetError(ValueError):
    """Raised when no frames are found and ``fail_on_empty`` is true."""


# ---------------------------------------------------------------------------
# Config / input resolution helpers
# ---------------------------------------------------------------------------


def _resolve_node_output_ref(value: Any, inputs: NodeInput) -> Any:
    """Resolve a ``{{nodes.*.output.<path>}}`` reference from ``inputs.data``.

    Non-string values and non-matching strings are returned unchanged. A
    matching reference whose dot-path is absent in ``inputs.data`` resolves
    to ``None``.
    """
    if not isinstance(value, str):
        return value
    match = _NODE_OUTPUT_RE.match(value)
    if not match:
        return value
    cursor: Any = inputs.data
    for segment in match.group("path").strip().split("."):
        if isinstance(cursor, dict) and segment in cursor:
            cursor = cursor[segment]
        else:
            return None
    return cursor


def _parse_s3_prefix(s3_uri: str) -> tuple[str, str]:
    """Parse an ``s3://bucket/prefix`` URI into ``(bucket, prefix/)``.

    The returned prefix always carries a trailing slash so key joins are
    unambiguous.

    Raises:
        ValueError: If the URI is not a well-formed ``s3://`` prefix URI.
    """
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 prefix URI: {s3_uri!r}")
    path = s3_uri[len("s3://") :]
    if "/" not in path:
        raise ValueError(f"Invalid S3 prefix URI (no key prefix): {s3_uri!r}")
    slash_idx = path.index("/")
    bucket = path[:slash_idx]
    prefix = path[slash_idx + 1 :]
    if not bucket or not prefix:
        raise ValueError(f"Invalid S3 prefix URI (empty bucket or prefix): {s3_uri!r}")
    if not prefix.endswith("/"):
        prefix += "/"
    return bucket, prefix


def _coerce_positive_float(value: Any) -> float | None:
    """Coerce config values (int/float/str, possibly blank) to a float > 0."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _coerce_poster_seconds(value: Any) -> float:
    """Seconds into the media of the poster frame; malformed input uses the default.

    ``0`` is meaningful (the first frame), so unlike ``_coerce_positive_float`` this
    accepts it. Blank, non-numeric, negative, NaN/infinite and absurdly large values
    fall back to :data:`DEFAULT_POSTER_FRAME_SECONDS` instead of failing the node: a
    bad poster setting must not stop the scrub track from being produced.
    """
    if value is None or isinstance(value, bool):
        return DEFAULT_POSTER_FRAME_SECONDS
    if isinstance(value, str):
        value = value.strip()
        if not value or value.startswith("{{"):
            return DEFAULT_POSTER_FRAME_SECONDS
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return DEFAULT_POSTER_FRAME_SECONDS
    if seconds != seconds or seconds < 0 or seconds > MAX_POSTER_FRAME_SECONDS:
        return DEFAULT_POSTER_FRAME_SECONDS
    return seconds


def poster_frame_index(frame_count: int, interval_seconds: float, seconds: float) -> int:
    """Index of the frame covering *seconds*, clamped into ``[0, frame_count - 1]``.

    Frame *i* covers ``[i * interval, (i + 1) * interval)`` (the cue mapping), so the
    covering frame is ``floor(seconds / interval)``. The small epsilon keeps
    ``0.3 / 0.1`` (``2.9999999999999996``) from landing one frame early. A media
    shorter than *seconds* yields its last frame.
    """
    if frame_count <= 0:
        raise ValueError("frame_count must be > 0")
    index = int(seconds / interval_seconds + 1e-9)
    return max(0, min(index, frame_count - 1))


def _frame_sort_key(key: str) -> tuple[str, tuple[tuple[int, int, str], ...], str]:
    """Natural-order sort key for a frame image key: ``frame_2`` before ``frame_10``.

    Cue timestamps are derived from a frame's POSITION in the list, so ordering is
    the cue mapping. Plain lexicographic ordering only happens to be correct for
    zero-padded producers (MediaConvert's ``f_.0000010.jpg``); an ffmpeg-style
    ``frame_%d.jpg`` sequence sorts ``frame_10`` before ``frame_2`` and every cue
    from the tenth frame on points at the wrong image.

    Digit runs in the filename compare numerically, everything else lexically. The
    directory leads the key and the raw name breaks ties, so ordering stays total
    and deterministic (identical to the old sort for zero-padded names).
    """
    directory, _, name = key.rpartition("/")
    chunks = tuple(
        (1, int(part), "") if part.isdigit() else (0, 0, part)
        for part in _DIGIT_RUN_RE.split(name)
        if part
    )
    return (directory, chunks, name)


def _is_frame_image(key: str, vtt_filename: str) -> bool:
    """True when *key* names a frame image (and not the VTT itself)."""
    name = key.rsplit("/", 1)[-1]
    if not name or name == vtt_filename:
        return False
    return name.lower().endswith(_IMAGE_EXTENSIONS)


def _list_frame_keys(ctx: NodeContext, bucket: str, prefix: str, vtt_filename: str) -> list[str]:
    """List frame image keys under ``s3://bucket/prefix`` (paginated, sorted).

    Uses the raw boto3 client because the frames prefix is not necessarily
    under this node's execution prefix (it may be the transcode working
    area of another node, or the Derived bucket) — the same precedent as
    the s3-copy node's managed-plane write.
    """
    paginator = ctx.s3.client.get_paginator("list_objects_v2")
    keys: list[str] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []) or []:
            key = obj.get("Key", "")
            if _is_frame_image(key, vtt_filename):
                keys.append(key)
    keys.sort(key=_frame_sort_key)
    return keys


def _frames_from_manifest(manifest: dict[str, Any]) -> list[str]:
    """Extract ordered frame S3 URIs from a finalize-style frame manifest."""
    frames = manifest.get("frames") or []
    entries: list[tuple[int, str]] = []
    for position, frame in enumerate(frames):
        if not isinstance(frame, dict):
            continue
        uri = frame.get("s3_uri") or ""
        if not isinstance(uri, str) or not uri.startswith("s3://"):
            continue
        if "/" not in uri[len("s3://") :]:
            continue  # bucket-only URI — cannot name a frame object
        index = frame.get("index")
        entries.append((index if isinstance(index, int) else position, uri))
    entries.sort(key=lambda item: item[0])
    return [uri for _, uri in entries]


# ---------------------------------------------------------------------------
# VTT generation
# ---------------------------------------------------------------------------


def format_vtt_timestamp(seconds: float) -> str:
    """Format seconds as a WebVTT ``HH:MM:SS.mmm`` timestamp."""
    if seconds < 0:
        seconds = 0.0
    total_ms = round(seconds * 1000)
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def build_thumbnail_vtt(
    frame_urls: list[str],
    interval_seconds: float,
    duration_seconds: float | None = None,
) -> str:
    """Build a WebVTT thumbnail track for interval-spaced frames.

    Frame ``i`` covers ``[i*interval, (i+1)*interval)``; when
    *duration_seconds* is known and falls inside the final cue, that cue's
    end is clamped to it (a clamp that would empty the cue is ignored).

    Args:
        frame_urls: Ordered cue image URLs (relative filenames or absolute
            URIs — written verbatim).
        interval_seconds: Seconds between consecutive frames (> 0).
        duration_seconds: Optional total media duration for the end clamp.

    Returns:
        The full WebVTT document text (trailing newline included).
    """
    if interval_seconds <= 0:
        raise ValueError(f"interval_seconds must be > 0 (got {interval_seconds!r})")

    lines = ["WEBVTT", ""]
    for i, url in enumerate(frame_urls):
        start = i * interval_seconds
        end = (i + 1) * interval_seconds
        if duration_seconds is not None and start < duration_seconds < end:
            end = duration_seconds
        lines.append(str(i + 1))
        lines.append(f"{format_vtt_timestamp(start)} --> {format_vtt_timestamp(end)}")
        lines.append(url)
        lines.append("")
    return "\n".join(lines) + "\n" if frame_urls else "WEBVTT\n"


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Generate a WebVTT track for the configured ``track_kind``.

    Flow (``thumbnails``):
        1. Resolve the frame set — explicit ``frames_prefix`` config
           (literal or node-output ref), else the upstream
           ``frame_manifest`` / ``frames_prefix`` / ``frame_prefix``.
        2. Resolve interval (config → manifest → 1s) and optional
           duration (clamps the final cue).
        3. Build the VTT (relative filenames by default) and write it
           into the frames prefix with ``Content-Type: text/vtt``.
        4. Emit the track location + a ready-to-register component.

    Args:
        ctx: Node execution context with pipeline identity and helpers.
        inputs: Node input payload from the immediate upstream node.

    Returns:
        NodeOutput whose ``data`` contains ``track``, ``component`` and
        ``frames`` (or ``status: skipped`` on an empty frame set when
        ``fail_on_empty`` is false).

    Raises:
        TrackKindError: If ``track_kind`` is not implemented.
        EmptyFrameSetError: If no frames are found and ``fail_on_empty``
            is true.
        ValueError: If no frames prefix can be resolved at all.
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config

    track_kind = str(config.get("track_kind") or TRACK_KIND_THUMBNAILS)
    if track_kind not in SUPPORTED_TRACK_KINDS:
        supported = ", ".join(sorted(SUPPORTED_TRACK_KINDS))
        raise TrackKindError(
            f"Unsupported track_kind {track_kind!r}; this version implements: {supported}."
        )

    return _generate_thumbnails_track(ctx, inputs, config, log)


def _locations(ctx: NodeContext, uri: str) -> list[dict[str, Any]]:
    """The registrable Locations of an object this node wrote or read, by storage root.

    1.2.1: the asset service takes ``{rootId, key}``. Frames and the VTT normally sit in the
    pipeline working bucket (``managed:pipeline-data``); a component whose bucket is not a
    managed root gets no Location, since it could never be registered as it is. The default
    pipelines copy these files into the Derived bucket (``s3-copy``) before registering.
    """
    roots = StorageRoots.from_environment(
        derived_bucket=getattr(ctx, "derived_bucket", "") or "",
        data_bucket=getattr(ctx, "data_bucket", "") or "",
    )
    try:
        return [roots.location(uri)]
    except UnknownStorageBucketError:
        logging.getLogger(__name__).warning(
            "generate-webvtt: %s is not in a managed storage root; component has no location",
            uri,
        )
        return []


def _generate_thumbnails_track(
    ctx: NodeContext,
    inputs: NodeInput,
    config: dict[str, Any],
    log: Any,
) -> NodeOutput:
    """Generate and persist the ``thumbnails`` WebVTT track."""
    vtt_filename = str(config.get("vtt_filename") or DEFAULT_VTT_FILENAME)
    url_style = str(config.get("url_style") or URL_STYLE_RELATIVE)
    if url_style not in (URL_STYLE_RELATIVE, URL_STYLE_ABSOLUTE):
        raise ValueError(
            f"Invalid url_style {url_style!r}; expected "
            f"'{URL_STYLE_RELATIVE}' or '{URL_STYLE_ABSOLUTE}'."
        )
    fail_on_empty = bool(config.get("fail_on_empty", True))

    data = inputs.data or {}
    manifest = data.get("frame_manifest") if isinstance(data, dict) else None
    manifest = manifest if isinstance(manifest, dict) else None

    # Forward the owning asset id for the downstream representation-register
    # (a node only receives its single immediate predecessor's output —
    # finalize/s3-copy precedent).
    source_asset_id = ""
    if isinstance(data, dict):
        source_asset_id = (
            data.get("source_asset_id")
            or data.get("asset_id")
            or (manifest.get("source_asset_id") if manifest else "")
            or ""
        )

    # 1. Resolve the frame set → (bucket, prefix, ordered frame keys).
    frames_prefix_cfg = _resolve_node_output_ref(config.get("frames_prefix"), inputs)
    prefix_uri = ""
    if isinstance(frames_prefix_cfg, str) and frames_prefix_cfg.strip():
        prefix_uri = frames_prefix_cfg.strip()
    else:
        for key in ("frames_prefix", "frame_prefix"):
            candidate = data.get(key) if isinstance(data, dict) else None
            if isinstance(candidate, str) and candidate.strip():
                prefix_uri = candidate.strip()
                break

    if prefix_uri and "{{" in prefix_uri:
        raise ValueError(
            f"Unresolved frames_prefix reference {prefix_uri!r}; the upstream "
            "output did not contain the referenced path."
        )

    frame_keys: list[str] = []
    bucket = ""
    prefix = ""
    if prefix_uri:
        bucket, prefix = _parse_s3_prefix(prefix_uri)
        frame_keys = _list_frame_keys(ctx, bucket, prefix, vtt_filename)
    elif manifest:
        frame_uris = _frames_from_manifest(manifest)
        if frame_uris:
            bucket, prefix = _parse_s3_prefix(frame_uris[0].rsplit("/", 1)[0] + "/")
            for uri in frame_uris:
                frame_bucket, frame_key = _split_s3_uri(uri)
                if frame_bucket != bucket or not frame_key.startswith(prefix):
                    raise ValueError(
                        "frame_manifest frames span multiple prefixes "
                        f"({uri!r} is outside s3://{bucket}/{prefix}); a single "
                        "co-located frame set is required for a WebVTT track."
                    )
                frame_keys.append(frame_key)
    else:
        raise ValueError(
            "No frame source: configure 'frames_prefix' or feed this node "
            "from an upstream that outputs a frame_manifest or a "
            "frames_prefix/frame_prefix field."
        )

    # 2. Resolve interval and optional duration.
    interval = _coerce_positive_float(config.get("interval_seconds"))
    if interval is None and manifest:
        interval = _coerce_positive_float(manifest.get("interval_seconds"))
    if interval is None:
        interval = DEFAULT_INTERVAL_SECONDS

    duration = _coerce_positive_float(
        _resolve_node_output_ref(config.get("duration_seconds"), inputs)
    )

    if not frame_keys:
        if fail_on_empty:
            raise EmptyFrameSetError(
                f"No frame images found under s3://{bucket}/{prefix} — "
                "nothing to build a thumbnail track from."
            )
        log.info(
            JOURNAL_EMPTY_FRAME_SET,
            extra={
                "journal_event": JOURNAL_EMPTY_FRAME_SET,
                "frames_prefix": f"s3://{bucket}/{prefix}",
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "track": None,
                "component": None,
                "components": [],
                "technical": {},
                "source_asset_id": source_asset_id,
                "frames": {"count": 0, "prefix": f"s3://{bucket}/{prefix}"},
            },
            status="skipped",
            error=f"No frame images found under s3://{bucket}/{prefix}.",
        )

    # 3. Build cue URLs and the VTT document. Relative URLs are the key
    # path *relative to the frames prefix* (not the bare basename), so
    # frame sets with nested keys under the prefix stay resolvable
    # against the VTT's location.
    if url_style == URL_STYLE_RELATIVE:
        frame_urls = [key[len(prefix) :] for key in frame_keys]
    else:
        frame_urls = [f"s3://{bucket}/{key}" for key in frame_keys]

    vtt_text = build_thumbnail_vtt(frame_urls, interval, duration)

    # 4. Write the track into the frames prefix (raw client: the prefix is
    # not under this node's execution prefix — s3-copy precedent).
    vtt_key = f"{prefix}{vtt_filename}"
    vtt_uri = f"s3://{bucket}/{vtt_key}"
    ctx.s3.client.put_object(
        Bucket=bucket,
        Key=vtt_key,
        Body=vtt_text.encode("utf-8"),
        ContentType=VTT_CONTENT_TYPE,
    )

    log.info(
        JOURNAL_TRACK_GENERATED,
        extra={
            "journal_event": JOURNAL_TRACK_GENERATED,
            "track_kind": TRACK_KIND_THUMBNAILS,
            "vtt_uri": vtt_uri,
            "cue_count": len(frame_urls),
            "interval_seconds": interval,
            "url_style": url_style,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # Infer the frame image format from the first frame key (JPEG default).
    first_frame = frame_keys[0].rsplit(".", 1)
    frame_format = first_frame[-1].lower() if len(first_frame) == 2 else "jpg"
    frame_format = {"jpg": "jpeg"}.get(frame_format, frame_format)

    vtt_component = {
        "kind": "webvtt",
        "format": "vtt",
        # ComponentSlot.INDEX — the cue-to-frame addressing track. TRACK_KIND_THUMBNAILS
        # ("thumbnails") is the VTT TRACK KIND, a different vocabulary that is still
        # correct in `technical.trackKind` and in the `track_kind` config; it was never a
        # component slot, so using it here produced a 400 the caller never saw.
        "role": "index",
        "locations": _locations(ctx, vtt_uri),
    }
    frames_component = {
        "kind": "frame_sequence",
        "format": frame_format,
        # ComponentSlot.FRAMES — the sequence carried as a descriptor.
        "role": "frames",
        "locations": _locations(ctx, f"s3://{bucket}/{prefix}"),
    }
    # The frame ``poster_frame_seconds`` in, addressable on its own, so a downstream
    # copy + register can make it the asset's poster. The frame_sequence component
    # above is the scrub track (a different structure and purpose) and cannot serve
    # as one. Not the first frame: that is usually a slate or a fade-in.
    poster_seconds = _coerce_poster_seconds(config.get("poster_frame_seconds"))
    poster_index = poster_frame_index(len(frame_keys), interval, poster_seconds)
    poster_key = frame_keys[poster_index]
    poster_uri = f"s3://{bucket}/{poster_key}"
    poster_component = {
        "kind": "image",
        "format": frame_format,
        # ComponentSlot.PRIMARY — the poster is the sole component of a single_file
        # representation, and `primary` is the only slot that structure allows.
        "role": "primary",
        "locations": _locations(ctx, poster_uri),
    }
    technical: dict[str, Any] = {
        "trackKind": TRACK_KIND_THUMBNAILS,
        "intervalSeconds": interval,
        "frameCount": len(frame_keys),
        "cueCount": len(frame_urls),
        "frameFormat": frame_format,
    }
    if duration is not None:
        technical["durationSeconds"] = duration

    return NodeOutput(
        data={
            "track": {
                "uri": vtt_uri,
                "bucket": bucket,
                "key": vtt_key,
                "track_kind": TRACK_KIND_THUMBNAILS,
                "format": "webvtt",
                "cue_count": len(frame_urls),
                "interval_seconds": interval,
                "url_style": url_style,
            },
            "component": vtt_component,
            # Complete ready-to-register component list for a downstream
            # representation-register (derive): the WebVTT index first (the
            # Asset Service resolver returns components[0] as the primary
            # component of a frame_sequence representation, and the playable
            # artifact for scrub previews is the VTT), then the frame set.
            # outputComponents accepts whole-field
            # ``{{nodes.*.output.components}}`` refs only, so the full list is
            # assembled here rather than composed in pipeline config.
            "components": [vtt_component, frames_component],
            "technical": technical,
            "source_asset_id": source_asset_id,
            "frames": {
                "count": len(frame_keys),
                "prefix": f"s3://{bucket}/{prefix}",
            },
            "poster": {
                "uri": poster_uri,
                "key": poster_key,
                "bucket": bucket,
                "frame_index": poster_index,
                "seconds": poster_index * interval,
                "component": poster_component,
                "components": [poster_component],
            },
        }
    )


def _split_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Split an ``s3://bucket/key`` URI into ``(bucket, key)``."""
    path = s3_uri[len("s3://") :]
    slash_idx = path.index("/")
    return path[:slash_idx], path[slash_idx + 1 :]
