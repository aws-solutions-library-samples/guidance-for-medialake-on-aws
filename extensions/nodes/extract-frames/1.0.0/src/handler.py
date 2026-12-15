"""``extract-frames`` — sub-second frame extraction with ffmpeg.

**Why this node exists.** Every distance threshold in the shot algorithm was measured on
frames **0.25 s apart** (``shots.COARSE_FPS = 4``). The managed extraction path cannot
produce that grid: ``mediaconvert-submit.frame_interval_seconds`` is an INTEGER with a
minimum of 1, so it floors at 1 fps. A sparser grid does not fail — it **over-cuts**,
applying a threshold calibrated on one quarter of the content change per pair, silently.
That is why ``shot-plan`` has an ``acknowledgeUncalibratedGrid`` flag at all, and this node
is what makes the flag unnecessary.

The rate comes from ``shots.COARSE_FPS`` rather than a local literal. Two constants that
must agree, spelled in two places, is how a calibration drifts: the extraction rate and the
rate the thresholds were measured at are THE SAME NUMBER, so there is one definition.

**Packaging: zip + the ``ffmpeg-python`` layer, not a container.** The layer ships static
ffmpeg/ffprobe binaries from ``imageio-ffmpeg`` and exists precisely so a zip node can
decode without an image build. ``audio-proxy`` is a container node for historical reasons;
nothing here needs one, and a container costs a build and a cold start per invocation.

**Disk is the binding constraint, and it is handled by construction.** Lambda's ``/tmp`` is
512 MB. At 4 fps a minute of content is ~240 frames, and a frame off a 720p proxy is tens of
kilobytes — so a whole programme extracted in one pass would not fit. Frames are therefore
produced in bounded sub-windows (``CHUNK_SECONDS``): ffmpeg writes one window, the frames
are uploaded, the files are deleted, and the next window starts. Peak disk is one window
regardless of asset length, which leaves the 15-minute TIMEOUT as the only real ceiling —
and that one is refused up front rather than discovered at minute fourteen.

**Frame naming is a contract, not a convention.** ``shot-plan`` and ``face-plan`` both
accept a key ending in a zero-padded ordinal of at least four digits before ``.jpg``, and
both order frames by that ORDINAL rather than lexicographically. The ordinal here is
GLOBAL — ``firstFrameIndex`` offsets it — so a windowed fan-out produces one continuous
sequence rather than several restarting at 1. Getting that wrong does not error: it
reorders the grid and invents boundaries where the sequence jumped.
"""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

# Add src to path for sibling module imports.
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (tests).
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
from node_middleware.shots import COARSE_FPS  # noqa: E402

__all__ = [
    "CHUNK_SECONDS",
    "DEFAULT_FPS",
    "DEFAULT_JPEG_QUALITY",
    "MAX_FRAMES",
    "ExtractFramesError",
    "build_ffmpeg_args",
    "chunk_windows",
    "estimate_frame_count",
    "frame_key",
    "handler",
    "parse_s3_uri",
]

logger = logging.getLogger(__name__)


class ExtractFramesError(ValueError):
    """Raised when frames cannot be extracted as requested.

    A ``ValueError`` subclass so the middleware classifies it non-retryable — a span that
    exceeds the frame cap fails identically on every attempt, and retrying a 15-minute
    decode three times is an expensive way to get the same answer.
    """


#: The extraction rate, taken from the algorithm's own calibration constant.
#:
#: NOT a local literal. `shots.COARSE_FPS` is the rate every distance threshold was
#: measured at; if this node defaulted to its own 4 and someone retuned the algorithm, the
#: two would diverge silently and the lane would be uncalibrated again with nothing to show
#: it. Importing it means the default cannot drift.
DEFAULT_FPS: float = float(COARSE_FPS)

#: Seconds of content per ffmpeg invocation.
#:
#: Sized so one window's frames fit ``/tmp`` with room to spare: 60 s at 4 fps is ~240
#: frames, tens of MB off a 720p proxy against a 512 MB budget. Deliberately not larger —
#: the only thing a bigger window buys is fewer process spawns, and the thing it risks is
#: the failure this constant exists to prevent.
CHUNK_SECONDS: float = 60.0

#: Hard cap on frames per invocation, checked BEFORE any decoding starts.
#:
#: 30,000 frames at 4 fps is just over two hours of content. The cap is not about disk (the
#: windowing handles that) but about TIME: the profile allows 900 s, and refusing a span
#: that cannot finish is far better than discovering it at minute fourteen with a
#: half-populated prefix that `shot-plan` would happily read as a complete asset.
MAX_FRAMES = 30_000

#: JPEG quality passed to ffmpeg's mjpeg encoder (2 = best, 31 = worst).
#:
#: 3 rather than 2: the difference is invisible to a 384-dim embedding of a whole frame and
#: saves roughly a fifth of the bytes on every frame of every asset. Not 5+, because
#: compression artefacts are exactly the kind of high-frequency change a cosine distance
#: between consecutive frames would read as content moving.
DEFAULT_JPEG_QUALITY = 3

#: Longest output width in pixels, or 0 to keep the source resolution (1.1.0). Downscale
#: only — a frame narrower than this is never enlarged.
#:
#: **This is a COST control, and it is the only one that works on a vision model.** A
#: multimodal model prices an image by its DIMENSIONS, not by its file size, so
#: :data:`DEFAULT_JPEG_QUALITY` — the obvious knob — changes the bytes and not the bill.
#: Measured on a 55-minute programme: 1245 frames at 1920x1080 cost 2,219,517 input
#: tokens, ~1,781 per frame, which was **100% of that run's $8.75 model spend**. At 1024
#: wide the same frames are ~786 tokens each.
#:
#: Why downscaling is safe for the two things that read these frames, and the reasoning is
#: different for each:
#:
#: * **The shot detector.** Its embeddings are DINOv2, which resizes its input to 224x224
#:   internally, so anything above that is thrown away before the vector is computed. Note
#:   what this does NOT touch: every threshold in ``medialake_node_core.shots`` is
#:   calibrated on the TEMPORAL spacing of the grid (0.25 s pairs at 4 fps), not on
#:   resolution. Changing width cannot over-cut; changing ``fps`` can.
#: * **The vision model.** It is asked which shots open a scene and what the setting is —
#:   a judgement about place, action and continuity. It is not asked to read text.
#:
#: And why it must be set PER NODE rather than globally: face work is the one consumer
#: that genuinely needs the pixels. On that same programme the clusters that turned out to
#: be background extras had a median face box of 0.050% of frame — about 21x21 px at
#: 1080p, and 11x11 at 1024. A pipeline that extracts its own frames for a face branch
#: must leave that branch at source resolution.
DEFAULT_MAX_WIDTH = 0

#: Digits in the frame ordinal. Six, so the sequence stays sortable past 100,000 frames —
#: `shot-plan` sorts numerically, but `face-plan` and a human both read the name.
_ORDINAL_DIGITS = 6

_FRAME_NAME = re.compile(rf"^frame_(\d{{{_ORDINAL_DIGITS},}})\.jpg$")


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split ``s3://bucket/key`` into its parts."""
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        raise ExtractFramesError(f"not an s3:// URI: {uri!r}")
    rest = uri[len("s3://") :]
    if "/" not in rest:
        raise ExtractFramesError(f"s3:// URI has no key: {uri!r}")
    bucket, _, key = rest.partition("/")
    if not bucket or not key:
        raise ExtractFramesError(f"s3:// URI has an empty bucket or key: {uri!r}")
    return bucket, key


def frame_key(prefix: str, ordinal: int) -> str:
    """The S3 key for one frame, at the ordinal both planners parse.

    ``ordinal`` is 1-based and GLOBAL across windows, which is what keeps a fan-out's
    frames in one continuous sequence.
    """
    if ordinal < 1:
        raise ExtractFramesError(f"frame ordinal must be >= 1, got {ordinal}")
    return f"{prefix.rstrip('/')}/frame_{ordinal:0{_ORDINAL_DIGITS}d}.jpg"


def estimate_frame_count(duration_seconds: float, fps: float) -> int:
    """How many frames a span yields, as ffmpeg counts them.

    ``ceil`` rather than ``round``: ffmpeg emits a frame at t=0 and then every 1/fps, so a
    4-second span at 4 fps is 16 frames, and a 4.1-second span is 17. Under-estimating here
    would let a span through the cap and then exceed it during extraction, which is the
    failure the cap exists to prevent.
    """
    if duration_seconds <= 0 or fps <= 0:
        return 0
    return math.ceil(duration_seconds * fps)


def chunk_windows(
    start_seconds: float, duration_seconds: float, *, chunk_seconds: float = CHUNK_SECONDS
) -> list[tuple[float, float]]:
    """Split a span into ``(start, duration)`` windows that each fit ``/tmp``.

    Windows are contiguous and non-overlapping, and the last one is short rather than
    padded — an over-long final window would ask ffmpeg to decode past the end of the
    stream, which succeeds and produces nothing but muddies the frame accounting.
    """
    if duration_seconds <= 0:
        return []
    if chunk_seconds <= 0:
        raise ExtractFramesError("chunk_seconds must be positive")
    windows: list[tuple[float, float]] = []
    remaining = duration_seconds
    cursor = start_seconds
    while remaining > 1e-9:
        span = min(chunk_seconds, remaining)
        windows.append((cursor, span))
        cursor += span
        remaining -= span
    return windows


def build_ffmpeg_args(
    ffmpeg: str,
    source_path: str,
    out_dir: str,
    *,
    fps: float,
    start_seconds: float,
    duration_seconds: float,
    first_ordinal: int,
    jpeg_quality: int = DEFAULT_JPEG_QUALITY,
    max_width: int = DEFAULT_MAX_WIDTH,
) -> list[str]:
    """The ffmpeg command for one window.

    ``-ss`` precedes ``-i`` on purpose: before the input it seeks by keyframe index without
    decoding the skipped span, which is the difference between a windowed extraction that
    scales and one that re-decodes the whole file for every window. The cost is that the
    seek lands on a keyframe, so a window can begin a few frames early — harmless here,
    because the grid is uniform and the ordinal, not the timestamp, is what places a frame.

    ``-start_number`` is what makes the ordinal global. Without it every window would
    restart at 1 and the second window would overwrite the first.

    ``max_width`` appends a scale to the SAME ``-vf`` chain as ``fps`` (1.1.0). One
    ``-vf``, because ffmpeg keeps only the last of repeated ``-vf`` flags — passing a
    second one silently discards the frame-rate filter and extracts every frame of the
    source, which is a 25x cost increase that produces a plausible-looking prefix.

    The filter is ``scale='min(iw,W)':-2``: ``min`` makes it DOWNSCALE-ONLY, so a source
    narrower than the cap is passed through rather than upscaled into invented detail, and
    ``-2`` derives the height from the aspect ratio rounded to an even number, which is
    what keeps a 16:9 frame 16:9 instead of stretching it.
    """
    if fps <= 0:
        raise ExtractFramesError(f"fps must be positive, got {fps}")
    if first_ordinal < 1:
        raise ExtractFramesError(f"first_ordinal must be >= 1, got {first_ordinal}")
    if max_width < 0:
        raise ExtractFramesError(f"max_width must be >= 0, got {max_width}")
    video_filter = f"fps={fps}"
    if max_width:
        video_filter = f"{video_filter},scale='min(iw,{max_width})':-2"
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-ss",
        f"{start_seconds:.3f}",
        "-t",
        f"{duration_seconds:.3f}",
        "-i",
        source_path,
        # No audio, no subtitles: this is a still-frame grid and decoding anything else is
        # time spent on bytes that are thrown away.
        "-an",
        "-sn",
        "-vf",
        video_filter,
        "-q:v",
        str(jpeg_quality),
        "-start_number",
        str(first_ordinal),
        os.path.join(out_dir, f"frame_%0{_ORDINAL_DIGITS}d.jpg"),
    ]


def _load_ffmpeg_exe() -> str:
    """Path to the static ffmpeg binary from the ``ffmpeg-python`` layer.

    Imported lazily, exactly as ``audio-proxy`` does, so the pure functions above are
    testable on a machine with no ffmpeg and the tests do not have to fake an import.
    """
    import imageio_ffmpeg  # noqa: PLC0415

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    """Run ffmpeg (indirected for testability)."""
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


def _probe_duration_seconds(ffmpeg: str, source_path: str) -> float | None:
    """Duration from ffmpeg's input banner, or None when it does not report one.

    None rather than a guess: the duration decides how many windows to run, and inventing
    one would either truncate the asset or spend the whole timeout decoding past its end.
    The caller falls back to the value the pipeline already probed.
    """
    result = _run_ffmpeg([ffmpeg, "-hide_banner", "-nostdin", "-i", source_path])
    match = re.search(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)", result.stderr or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _uploaded_frames(ctx: NodeContext, out_dir: str, bucket: str, prefix: str) -> list[str]:
    """Upload one window's frames and delete each local copy as it lands.

    Deleting inside the loop rather than after it is what bounds peak disk to a window's
    worth even if a window turns out denser than expected.
    """
    keys: list[str] = []
    for name in sorted(os.listdir(out_dir)):
        if not _FRAME_NAME.match(name):
            continue
        local = os.path.join(out_dir, name)
        key = f"{prefix.rstrip('/')}/{name}"
        ctx.s3.client.upload_file(local, bucket, key)
        os.unlink(local)
        keys.append(key)
    return keys


def _map_item(data: dict[str, Any]) -> dict[str, Any]:
    """The single window inside a ``map-items`` chunk document, or ``data`` unchanged.

    A Map chunk's input document is
    ``{items, chunk_index, chunk_id, chunk_key, item_range, map_run_id}`` — the planned
    window is inside ``items``, NOT at the top level. Reading the document as though it
    were the window is the exact mistake `face-detect._chunk_window` was written to fix
    ("every fan-out invocation failed"), and this node repeated it: the window fields were
    read straight off ``data``, so under a real fan-out every invocation found no
    ``source_uri`` and failed with "no source video" while the plan was perfectly correct.
    Found on the first live run of the extraction fan-out.

    A chunk carrying more than one window is REFUSED rather than partly processed, for the
    same reason `face-detect` refuses it: this node's ordinal block, its expected-count
    reporting and its output prefix are all per-window, so a chunk of three would extract
    the first and silently drop two — which reads downstream as an asset that simply has
    fewer frames.
    """
    items = data.get("items")
    if not isinstance(items, list):
        return data
    if len(items) != 1:
        raise ValueError(
            f"this chunk carries {len(items)} windows; extract-frames extracts exactly one "
            "per invocation, so set the map-items chunking to "
            "{strategy: size, chunk_size: 1} — a larger chunk would extract the first "
            "window and drop the rest, leaving a frame prefix that reads as a complete "
            "but shorter asset"
        )
    item = items[0]
    if not isinstance(item, dict):
        raise ValueError(
            f"map item must be an object, got {type(item).__name__}; "
            "frame-extract-plan emits one window object per item"
        )
    return item


def _from_item(config: dict[str, Any], data: dict[str, Any], *names: str) -> Any:
    """The first of ``names`` present in config, else in the map item.

    Both spellings and both places, because this node runs BOTH standalone (its window comes
    from config) and as a `map-items` processor (its window comes from `frame-extract-plan`
    as the map ITEM, which arrives nested in ``data['items'][0]``). Reading config only was a
    real defect: every window would have ignored its item, extracted the whole asset, and
    either tripped the frame cap or written every window's frames over the same ordinals.

    Config is checked first for the fields an author sets (the source, the asset). The
    window's own geometry is read through :func:`_planned` instead, which puts the plan
    first.
    """
    for source in (config, _map_item(data) if isinstance(data, dict) else data):
        if not isinstance(source, dict):
            continue
        for name in names:
            value = source.get(name)
            if value not in (None, ""):
                return value
    return None


def _planned(config: dict[str, Any], data: dict[str, Any], *names: str) -> Any:
    """A field the PLAN owns: the map item's value first, then config.

    The rate, the span, the ordinal block and the prefix of a planned window are one
    consistent set computed by `frame-extract-plan`, and the plan publishes the same rate
    as ``frame_interval_seconds`` to every consumer that times the frames. Config cannot
    win here, because deploy writes each parameter's manifest default into it
    (``fps: 4``, ``startSeconds: 0``, ``firstFrameIndex: 0``) whenever the node's settings
    leave it out, and the handler cannot tell an injected default from a typed value. With
    config first, a 1 fps plan was extracted at 4 fps while the consumers timed frames
    1 s apart, so every appearance landed at four times its real time and past the end of
    the asset; and every window seeked to 0 and wrote the first window's ordinals.

    Outside a fan-out (no ``items`` in the input) there is no plan, and this is
    :func:`_from_item`: config first, then the upstream data.
    """
    if not (isinstance(data, dict) and isinstance(data.get("items"), list)):
        return _from_item(config, data, *names)
    item = _map_item(data)
    for name in names:
        value = item.get(name)
        if value not in (None, ""):
            return value
    return _from_item(config, {}, *names)


#: What this node reads, in preference order. Mirrors the manifest's ``consumes.accepts``.
#: Only consulted when the node runs standalone: as a `frame-extract-plan` processor the
#: window item already carries the `source_uri` the plan resolved once for the whole fan-out.
SOURCE_ACCEPTS = ("proxy/viewing", "source/original")


def _resolve_source_uri(config: dict[str, Any], data: dict[str, Any], ctx: Any = None) -> str:
    """The video to extract from.

    Uses the same config-then-item resolution as every other window field, so a map item may
    spell it either way. `output_location` is included because that is what
    `mediaconvert-proxy-finalize` calls it, and `frame-extract-plan` emits `source_uri`.

    The item's ``source_uri`` is the NORMAL path and stays first: `frame-extract-plan`
    resolves the subject once and stamps the answer onto every window, so a fan-out over
    N windows does one resolve rather than N. The subject fallback below only matters when
    this node is driven directly rather than as a plan's processor — hence
    ``consumes.subject: optional`` in the manifest, not ``required``: a map processor's
    context need not carry the run's subject, and failing the whole fan-out over a
    declaration it does not use would be worse than the problem being solved.
    """
    candidates = (
        _from_item(config, data, "sourceUri", "source_uri"),
        _from_item(config, data, "output_location", "outputLocation"),
        _from_item(config, data, "s3_uri", "s3Uri", "uri"),
    )
    for value in candidates:
        if isinstance(value, str) and value.strip().startswith("s3://"):
            return value.strip()
        if isinstance(value, dict):
            inner = value.get("uri") or value.get("s3_uri")
            if isinstance(inner, str) and inner.strip().startswith("s3://"):
                return inner.strip()

    subject = getattr(ctx, "subject", None)
    if subject is not None:
        try:
            uri = subject.primary().uri
        except Exception:  # noqa: BLE001 - no entry point / no components
            uri = None
        if isinstance(uri, str) and uri.strip().startswith("s3://"):
            return uri.strip()

    raise ExtractFramesError(
        "no source video. Provide 'sourceUri', or wire an upstream node that emits "
        "'output_location' (mediaconvert-proxy-finalize does), or run this as the processor "
        "of a 'frame-extract-plan' fan-out, whose items carry 'source_uri'. Standalone, this "
        f"node resolves the run's subject against accepts={list(SOURCE_ACCEPTS)}. Extraction "
        "reads the viewing proxy rather than the original: the design is explicit that shot detection "
        "runs on the H.264 proxy, and decoding an MXF original would spend the whole budget."
    )


def _positive_float(value: Any, default: float) -> float:
    try:
        candidate = float(value)
    except (TypeError, ValueError):
        return default
    return candidate if candidate > 0 else default


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Extract a uniform frame grid at a sub-second interval and upload it.

    Returns:
        NodeOutput carrying ``frames_prefix`` (what ``shot-plan`` lists),
        ``extracted_fps`` (what ``shot-plan`` takes as ``sourceFps``), the frame count and
        the ordinal range — plus ``grid_is_calibrated``, so an operator can see from the
        run that the boundaries downstream are trustworthy.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = dict(inputs.data or {}) if isinstance(inputs.data, dict) else {}

    source_uri = _resolve_source_uri(config, data, ctx)
    src_bucket, src_key = parse_s3_uri(source_uri)

    fps = _positive_float(_planned(config, data, "fps"), DEFAULT_FPS)
    start_seconds = max(
        0.0, _positive_float(_planned(config, data, "start_seconds", "startSeconds"), 0.0)
    )
    jpeg_quality = int(config.get("jpegQuality") or DEFAULT_JPEG_QUALITY)
    # `or DEFAULT` rather than a presence check, so an explicit 0 and an absent value
    # both mean "source resolution" — 0 IS the documented way to switch the cap off, and
    # a variable substituted as an empty string must not become a crash.
    max_width = int(config.get("maxWidth") or DEFAULT_MAX_WIDTH)
    max_frames = int(config.get("maxFrames") or MAX_FRAMES)

    asset_id = str(_from_item(config, data, "assetId", "asset_id") or "").strip()
    if not asset_id:
        raise ExtractFramesError(
            "no assetId. The frames prefix is scoped by asset, and writing a grid where "
            "another asset's frames live would make a shot lane describe the wrong video."
        )

    bucket = ctx.data_bucket or os.environ.get("DATA_BUCKET", "")
    if not bucket:
        raise ExtractFramesError("no data bucket configured; frames have nowhere to go")
    prefix = str(
        _planned(config, data, "output_prefix", "outputPrefix")
        or f"{(ctx.execution_prefix or '').rstrip('/')}/frames/{asset_id}"
    ).strip("/")

    ffmpeg = _load_ffmpeg_exe()
    work_dir = tempfile.mkdtemp(prefix="extract-frames-")
    try:
        source_path = os.path.join(work_dir, "source")
        ctx.s3.client.download_file(src_bucket, src_key, source_path)

        duration = _positive_float(
            _planned(config, data, "duration_seconds", "durationSeconds"), 0.0
        )
        if duration <= 0:
            probed = _probe_duration_seconds(ffmpeg, source_path)
            if probed is None or probed <= 0:
                raise ExtractFramesError(
                    "could not determine the video duration, and none was configured. "
                    "Set 'durationSeconds' — without it there is no way to know how many "
                    "windows to run, and guessing either truncates the asset or spends "
                    "the whole timeout decoding past its end."
                )
            duration = max(0.0, probed - start_seconds)

        planned = estimate_frame_count(duration, fps)
        if planned > max_frames:
            raise ExtractFramesError(
                f"{planned} frames ({duration:.1f}s at {fps} fps) exceeds the {max_frames} "
                "cap for one invocation. This is a TIME limit, not a disk one: extraction "
                "is windowed so disk is bounded, but a span this long cannot finish inside "
                "the function timeout. Split it with 'startSeconds'/'durationSeconds' and "
                "fan out over map-items — this node is item_isolated for exactly that, and "
                "'firstFrameIndex' keeps the ordinals continuous."
            )

        first_index = int(_planned(config, data, "first_frame_index", "firstFrameIndex") or 0)
        if first_index < 0:
            raise ExtractFramesError(f"firstFrameIndex must be >= 0, got {first_index}")

        frames_dir = os.path.join(work_dir, "frames")
        os.makedirs(frames_dir, exist_ok=True)

        keys: list[str] = []
        ordinal = first_index + 1
        for window_start, window_duration in chunk_windows(start_seconds, duration):
            args = build_ffmpeg_args(
                ffmpeg,
                source_path,
                frames_dir,
                fps=fps,
                start_seconds=window_start,
                duration_seconds=window_duration,
                first_ordinal=ordinal,
                jpeg_quality=jpeg_quality,
                max_width=max_width,
            )
            result = _run_ffmpeg(args)
            if result.returncode != 0:
                raise ExtractFramesError(
                    f"ffmpeg failed on the window at {window_start:.1f}s "
                    f"({window_duration:.1f}s): {(result.stderr or '').strip()[:400]}"
                )
            window_keys = _uploaded_frames(ctx, frames_dir, bucket, prefix)
            keys.extend(window_keys)
            ordinal += len(window_keys)

        if not keys:
            raise ExtractFramesError(
                f"ffmpeg produced no frames from {source_uri}. A video that decodes but "
                "yields nothing at this rate is not an empty asset — it is a source this "
                "node could not read, and an empty prefix would read downstream as a "
                "single-shot video."
            )

        calibrated = fps >= DEFAULT_FPS
        if not calibrated:
            log.warning(
                "extract-frames: grid is below the calibrated rate",
                extra={"fps": fps, "calibrated_fps": DEFAULT_FPS},
            )

        # A window that emits fewer frames than its span implies is not an error and cannot
        # corrupt the sequence — the consumer orders by ordinal and slices positionally — but
        # it DOES shift every later frame's inferred time by the missing fraction, because
        # time is derived from position. So the discrepancy is reported rather than left to be
        # inferred later from a boundary that looks slightly wrong.
        shortfall = planned - len(keys)
        if shortfall:
            log.warning(
                "extract-frames: frame count differs from the plan",
                extra={
                    "expected_frame_count": planned,
                    "frame_count": len(keys),
                    "shortfall": shortfall,
                    "start_seconds": start_seconds,
                    "duration_seconds": duration,
                },
            )

        log.info(
            "extract-frames: grid extracted",
            extra={
                "asset_id": asset_id,
                "frame_count": len(keys),
                "fps": fps,
                "duration_seconds": duration,
                "windows": len(chunk_windows(start_seconds, duration)),
                "grid_is_calibrated": calibrated,
            },
        )

        return NodeOutput(
            data={
                # What `shot-plan` lists. A trailing slash so a listing cannot pick up a
                # sibling prefix that happens to share this one's leading characters.
                "frames_prefix": f"s3://{bucket}/{prefix}/",
                # What `shot-plan` takes as `sourceFps`: the rate the frames in the prefix
                # REPRESENT, which is this node's output rate and not the video's.
                "extracted_fps": fps,
                "frame_count": len(keys),
                # What the plan predicted, and the gap if any. Both on the output so a fold
                # step or an operator can see a short window without reading logs — the
                # symptom otherwise appears much later as a boundary a fraction of a second
                # off, which is not traceable to here.
                "expected_frame_count": planned,
                "frame_shortfall": shortfall,
                "first_frame_index": first_index,
                "last_frame_index": first_index + len(keys),
                "start_seconds": start_seconds,
                "duration_seconds": duration,
                "asset_id": asset_id,
                # Surfaced so the run itself answers the shot-detection calibration question,
                # without
                # anyone opening an artifact.
                "grid_is_calibrated": calibrated,
            }
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
