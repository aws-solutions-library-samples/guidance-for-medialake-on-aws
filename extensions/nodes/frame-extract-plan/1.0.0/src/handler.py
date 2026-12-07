"""``frame-extract-plan`` — window a long asset for a frame-extraction fan-out.

**Why this exists.** `extract-frames` refuses a span it cannot finish inside a Lambda
timeout — roughly two hours at the calibrated 4 fps — because a half-populated frame prefix
reads downstream as a complete but truncated asset: `shot-plan` would list it and publish a
lane for a video that stops early. Refusing is the right failure, but two hours is not an
acceptable ceiling for broadcast material. This node removes it by splitting the asset into
windows that `map-items` fans out over, each one comfortably inside a single invocation.

**The whole difficulty is the ordinal.** Every window of ONE PLAN writes into one shared
prefix, and `shot-plan` orders that prefix by the frame ordinal in each key. If two windows
chose overlapping ordinals they would overwrite each other's frames; if the numbering
depended on how many frames the previous window *actually* produced, an independent
invocation would have no way to know it.

**One plan, one prefix — which is why the prefix carries the node instance.** The ordinals
are only disjoint WITHIN a plan: two plans at different rates number the same picture
differently, so sharing a prefix means the later one silently overwrites part of the
earlier grid. Up to 1.1.0 the default prefix was a function of the asset and the run only,
and the scene pipeline — which runs a 4 fps grid for shots and a 1 fps grid for faces —
corrupted both every time. See the prefix computation in :func:`handler` for the measured
consequence.

So ordinals are **absolute-time based**: window at ``start_seconds`` owns the block beginning
at ``floor(start_seconds * fps)``, plus a per-window margin so the block is strictly wider
than the frames it holds. Each window therefore owns a disjoint range by construction,
whatever ffmpeg emits inside it, and no window needs to know anything about any other.

**That numbering has two kinds of consumer, and 1.0.0 only accounted for one.**
`shot-plan.select_coarse_frames` LISTS the prefix and slices the sorted key list positionally
(``frame_keys[::stride]``), so it needs correct ORDER and nothing else — against it a
reserved-but-unused ordinal really is invisible. `shot-window-plan` does the opposite: it
turns a time into a key by arithmetic and never lists, so for it the margin is not an
internal detail but part of the ordinal's definition, and a consumer that does not know the
margin addresses the wrong frame without failing. Both numbers it needs — ``window_seconds``
and ``ordinal_margin`` — are therefore PUBLISHED in this node's output rather than left to be
restated at the other end.

**What a short window costs, stated plainly.** Because the consumer derives time from
POSITION, a window that emits fewer frames than its span implies shifts every later frame's
inferred time by the missing fraction. It cannot corrupt the sequence and it cannot
accumulate across many windows unless many are short, but it is real — which is why
`extract-frames` reports expected against actual so a short window is visible in the run
rather than inferred later from a boundary that looks slightly wrong.
"""

from __future__ import annotations

import logging
import math
import os
import sys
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
    "DEFAULT_FPS",
    "DEFAULT_WINDOW_SECONDS",
    "MAX_WINDOWS",
    "ORDINAL_MARGIN",
    "FrameExtractPlanError",
    "build_windows",
    "first_frame_index",
    "handler",
    "resolve_duration_seconds",
]

logger = logging.getLogger(__name__)


class FrameExtractPlanError(ValueError):
    """Raised when a plan cannot be built. Non-retryable: a missing duration or an absurd
    window size fails identically on every attempt."""


#: The extraction rate, from the algorithm's own calibration constant — not a local 4.
DEFAULT_FPS: float = float(COARSE_FPS)

#: Content seconds per window, i.e. per `extract-frames` invocation.
#:
#: 300 s at 4 fps is 1,200 frames. Sized against the DECODE budget rather than the frame
#: count: the profile allows 900 s, and even if a proxy decodes only at real time — which is
#: pessimistic for 720p H.264 — five minutes of content plus its uploads finishes with a wide
#: margin. Larger windows would mean fewer invocations and a real risk of the one failure
#: this whole design exists to avoid; smaller ones only add spawns.
DEFAULT_WINDOW_SECONDS: float = 300.0

#: Guard on plan size. 500 windows at the default is over 41 hours of content, so hitting it
#: means the duration is wrong (a metadata unit error, usually milliseconds read as seconds)
#: rather than that the asset is genuinely that long. Failing here beats fanning out a
#: thousand invocations against a number nobody checked.
MAX_WINDOWS = 500

#: Spare ordinals reserved at the end of every window's block.
#:
#: Without this the blocks are EXACTLY the predicted frame count wide — at 4 fps a 300 s
#: window predicts 1,200 frames and owns ordinals 0–1,199 — so a window that emitted one
#: frame more than predicted would write over the next window's first frame. And it can:
#: ``-ss`` seeks to a keyframe, so a window may begin marginally before its nominal start and
#: the ``fps`` filter can yield an extra sample at the boundary.
#:
#: 8 is far more slack than a boundary can plausibly produce while staying negligible against
#: a 1,200-frame block.
#:
#: **It is NOT free, and this comment used to claim it was.** The old reasoning — "the ordinal
#: is only used to ORDER the keys, so unused numbers are invisible downstream" — held for
#: `shot-plan`, which lists the prefix and slices the sorted list positionally, and is false
#: for `shot-window-plan`, which turns a TIME into a key by arithmetic and never lists
#: anything. Flat arithmetic lands ``window_index * ORDINAL_MARGIN`` short: for the windows
#: after the first it addresses either a reserved gap (the frame does not exist, the window
#: fails at the model) or a real frame from earlier in the programme, two seconds per window
#: boundary off. Measured on a 55-minute screener: ordinals present 1..13201 against 13121
#: frames, ten gaps of exactly eight at every 300 s, and a window killed by
#: ``Failed to download .../frame_007248.jpg``.
#:
#: So the margin is part of the ADDRESSING contract, not an internal detail, and it is
#: published in this node's output (``ordinal_margin``, with ``window_seconds``) for the same
#: reason ``frame_interval_seconds`` is: a consumer that re-derives it is a second place the
#: number can drift, and drift here does not fail — it reads the wrong pictures.
ORDINAL_MARGIN = 8


def first_frame_index(start_seconds: float, fps: float, *, window_index: int = 0) -> int:
    """The ordinal block a window starting at ``start_seconds`` owns.

    Absolute-time based (``floor(start_seconds * fps)``) plus a per-window margin, so blocks
    are monotonic AND strictly wider than the frames they hold. Monotonic-and-disjoint is the
    whole requirement; mapping an ordinal back to a timestamp is not, because the consumer
    derives time from position.

    ``floor`` rather than ``round``: rounding would let two windows half a frame apart claim
    the same starting ordinal. Floor is monotonic in ``start_seconds``, which is the property
    that matters.
    """
    if fps <= 0:
        raise FrameExtractPlanError(f"fps must be positive, got {fps}")
    if start_seconds < 0:
        raise FrameExtractPlanError(f"start_seconds must be >= 0, got {start_seconds}")
    if window_index < 0:
        raise FrameExtractPlanError(f"window_index must be >= 0, got {window_index}")
    return int(math.floor(start_seconds * fps)) + window_index * ORDINAL_MARGIN


def build_windows(
    duration_seconds: float,
    *,
    fps: float = DEFAULT_FPS,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
    start_seconds: float = 0.0,
) -> list[dict[str, Any]]:
    """One descriptor per `extract-frames` invocation.

    Windows tile the span exactly: contiguous, non-overlapping, and the last one short rather
    than padded. A gap would silently drop content; an overlap would extract the same content
    twice, and a duplicated frame is a zero-distance pair the detector reads as a static shot.
    """
    if duration_seconds <= 0:
        raise FrameExtractPlanError(
            f"duration_seconds must be positive, got {duration_seconds}. An empty plan would "
            "fan out over nothing and leave an empty prefix, which reads downstream as a "
            "single-shot video."
        )
    if window_seconds <= 0:
        raise FrameExtractPlanError(f"window_seconds must be positive, got {window_seconds}")
    if fps <= 0:
        raise FrameExtractPlanError(f"fps must be positive, got {fps}")

    count = int(math.ceil(duration_seconds / window_seconds))
    if count > MAX_WINDOWS:
        raise FrameExtractPlanError(
            f"{count} windows exceeds the {MAX_WINDOWS} cap for one plan "
            f"({duration_seconds:.0f}s at {window_seconds:.0f}s per window). At the default "
            "that is over 41 hours, so the duration is far more likely wrong than the asset "
            "that long — check whether it was reported in milliseconds."
        )

    windows: list[dict[str, Any]] = []
    remaining = duration_seconds
    cursor = start_seconds
    index = 0
    while remaining > 1e-9:
        span = min(window_seconds, remaining)
        windows.append(
            {
                "window_index": index,
                "start_seconds": round(cursor, 3),
                "duration_seconds": round(span, 3),
                # Absolute-time based plus a margin, so this window's block cannot collide
                # with any other's however many frames ffmpeg actually emits in either.
                "first_frame_index": first_frame_index(cursor, fps, window_index=index),
                "fps": fps,
                # Carried per item so the processor needs nothing from the plan except its
                # own item — a map iteration sees one item, not the envelope.
                "expected_frame_count": int(math.ceil(span * fps)),
            }
        )
        cursor += span
        remaining -= span
        index += 1
    return windows


def resolve_duration_seconds(
    config: dict[str, Any], data: dict[str, Any], ctx: Any = None
) -> float:
    """The asset's duration, from config, the upstream technical metadata, or the asset.

    `mediaconvert-proxy-finalize` reports ``technical.duration_seconds``, which is why this
    node used to sit after it rather than probing the media itself: the pipeline already paid
    for that probe, and a second one would download the whole proxy to learn one number.

    With the MediaConvert leg removed there is no upstream reporting it, so the third source
    is the ASSET — ``AssetAccessor.get_duration_seconds`` reads the probed duration off the
    asset: its ``technical.general`` metadata namespace first, then its representations'
    own technical blocks (a video ingested through the default pipeline arrives with an
    empty metadata namespace but a ``durationSeconds`` on both its original and its proxy).
    Same argument, one step further back: the probe was already paid for, just earlier and
    by a different pipeline. It is also the value the Asset Service validates segment time
    ranges against, so planning against it cannot disagree with the write that follows.

    Refuses rather than guessing. A wrong duration does not fail — it truncates the asset or
    fans out windows past its end — so there is no safe default to fall back on.
    """
    explicit = config.get("durationSeconds")
    if explicit not in (None, ""):
        try:
            candidate = float(explicit)
        except (TypeError, ValueError) as exc:
            raise FrameExtractPlanError(
                f"durationSeconds is not a number: {explicit!r}"
            ) from exc
        if candidate > 0:
            return candidate
        raise FrameExtractPlanError(f"durationSeconds must be positive, got {candidate}")

    for source in (data.get("technical"), data.get("technical_metadata"), data):
        if not isinstance(source, dict):
            continue
        for key in ("duration_seconds", "durationSeconds"):
            value = source.get(key)
            if value in (None, ""):
                continue
            try:
                candidate = float(value)
            except (TypeError, ValueError):
                continue
            if candidate > 0:
                return candidate

    asset_id = str(config.get("assetId") or data.get("asset_id") or "").strip()
    accessor = getattr(ctx, "assets", None)
    if accessor is not None and asset_id:
        probed = accessor.get_duration_seconds(asset_id)
        if probed is not None:
            try:
                candidate = float(probed)
            except (TypeError, ValueError):
                candidate = 0.0
            if candidate > 0:
                return candidate

    raise FrameExtractPlanError(
        "no duration. Set 'durationSeconds', or wire an upstream that reports "
        "'technical.duration_seconds', or ingest the asset through a pipeline that probes it "
        "— this node reads the probed duration off the asset itself, from its "
        "technical.general metadata namespace or from its representations' technical blocks. "
        "Guessing is not an option: a wrong duration truncates the asset or fans out windows "
        "past its end, and neither fails visibly."
    )


#: What this node reads, in preference order. Mirrors the manifest's ``consumes.accepts``:
#: the middleware pre-resolves the run's subject from that declaration, and this constant is
#: what the refusal below names so an operator is told which representations were looked for.
SOURCE_ACCEPTS = ("proxy/viewing", "source/original")


def _subject_uri(ctx: Any) -> str:
    """The middleware-resolved subject's primary component URI, or ``""``.

    This is what removes the pipeline's MediaConvert leg. The template used to run
    ``mediaconvert-submit`` → ``wait-for-async-job`` → ``mediaconvert-proxy-finalize``
    purely to MANUFACTURE a ``source_uri`` for this node — transcoding the original to a
    fresh 720p proxy while the asset already carried a registered, durable 1080p
    ``proxy/viewing`` from the default video pipeline. A full MediaConvert job, its
    per-output-minute billing and its task-token wait, to produce a worse copy of
    something that already existed.

    The manifest declares ``accepts: ["proxy/viewing", "source/original"]``, so the
    resolver hands back the proxy when there is one and falls back to the original when
    there is not — which is what ``extract-frames``' own docstring always said this
    should read ("shot detection runs on the H.264 proxy, and
    decoding an MXF original would spend the whole budget").
    """
    subject = getattr(ctx, "subject", None)
    if subject is None:
        return ""
    try:
        uri = subject.primary().uri
    except Exception:  # noqa: BLE001 - no entry point / no components
        return ""
    return uri.strip() if isinstance(uri, str) and uri.strip().startswith("s3://") else ""


def _resolve_source_uri(config: dict[str, Any], data: dict[str, Any], ctx: Any = None) -> str:
    """The video every window will extract from.

    An explicit location still wins: a caller pointing at specific bytes (an
    execution-scoped intermediate an upstream node just wrote) means it, and the
    resolved subject would be the wrong answer. The subject is the FALLBACK, which is
    the case that used to need a MediaConvert job.
    """
    candidates = (
        config.get("sourceUri"),
        data.get("output_location"),
        data.get("source_uri"),
        data.get("s3_uri"),
        data.get("uri"),
    )
    for value in candidates:
        if isinstance(value, str) and value.strip().startswith("s3://"):
            return value.strip()
        if isinstance(value, dict):
            inner = value.get("uri") or value.get("s3_uri")
            if isinstance(inner, str) and inner.strip().startswith("s3://"):
                return inner.strip()

    subject_uri = _subject_uri(ctx)
    if subject_uri:
        return subject_uri

    raise FrameExtractPlanError(
        "no source video. This node resolves the run's subject asset against "
        f"accepts={list(SOURCE_ACCEPTS)}, so the usual cause is an asset with neither "
        "registered — run the default video pipeline first, or set 'sourceUri' explicitly "
        "to point at specific bytes."
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Plan the extraction windows for a `map-items` fan-out.

    Returns:
        NodeOutput carrying ``windows`` (the map items), ``frames_prefix`` (the ONE prefix
        every window writes into and `shot-plan` later lists), and the rate and totals.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = dict(inputs.data or {}) if isinstance(inputs.data, dict) else {}

    asset_id = str(config.get("assetId") or data.get("asset_id") or "").strip()
    if not asset_id:
        raise FrameExtractPlanError(
            "no assetId. The frames prefix is scoped by asset, and every window must be "
            "given the SAME prefix or `shot-plan` would list only part of the grid."
        )

    source_uri = _resolve_source_uri(config, data, ctx)
    duration = resolve_duration_seconds(config, data, ctx)

    try:
        fps = float(config.get("fps") or DEFAULT_FPS)
    except (TypeError, ValueError):
        fps = DEFAULT_FPS
    if fps <= 0:
        fps = DEFAULT_FPS

    try:
        window_seconds = float(config.get("windowSeconds") or DEFAULT_WINDOW_SECONDS)
    except (TypeError, ValueError):
        window_seconds = DEFAULT_WINDOW_SECONDS

    bucket = ctx.data_bucket or os.environ.get("DATA_BUCKET", "")
    if not bucket:
        raise FrameExtractPlanError("no data bucket configured; frames have nowhere to go")

    # ONE prefix for every window OF THIS PLAN, and a DIFFERENT one for any other plan in
    # the same run. Computed here rather than left to each invocation's default so the
    # value is explicit in the plan and `shot-plan` can be wired from THIS node — after a
    # fan-out the map's own output is a manifest, not a prefix.
    #
    # The instance id is what makes it per-plan, and leaving it out was a real defect
    # rather than a theoretical one. Up to 1.1.0 the default was
    # `{execution_prefix}/frames/{asset_id}`, which is a function of the ASSET and the RUN
    # — so two extractions of the same asset in one run collided by construction. The
    # scene pipeline runs exactly two: a 4 fps grid for shot detection and a 1 fps grid
    # for faces. Measured on a 55-minute asset: 13,121 frames written at 4 fps, then 3,281
    # written at 1 fps into the same prefix, leaving 13,137 keys — 3,265 of the 4 fps
    # pictures replaced by 1 fps pictures taken at a different moment. `face-plan` then
    # LISTED that prefix, found 13,137 keys where it expected 3,281, and timestamped them
    # by position at one second apart: every appearance landed at 4.00x its real time, so
    # the people attached to a scene had nothing to do with it.
    #
    # Neither grid is wrong on its own, and neither node misbehaved — the collision is in
    # the naming. Both numbers that define an ordinal grid (the rate and the window pitch)
    # are per-instance config, so the only honest discriminator is the instance itself.
    instance_id = str(getattr(ctx, "instance_id", "") or "").strip("/")
    if not instance_id:
        raise FrameExtractPlanError(
            "no instance_id on the node context. It scopes the frames prefix, and without "
            "it two extraction plans for one asset in one run write into the same keys: "
            "the later rate overwrites part of the earlier grid and a consumer that lists "
            "the prefix reads a mixture, which produces wrong timestamps rather than an "
            "error."
        )
    prefix = str(
        config.get("outputPrefix")
        or f"{(ctx.execution_prefix or '').rstrip('/')}/frames/{asset_id}/{instance_id}"
    ).strip("/")

    windows = build_windows(duration, fps=fps, window_seconds=window_seconds)
    for window in windows:
        window["source_uri"] = source_uri
        window["asset_id"] = asset_id
        window["output_prefix"] = prefix

    total_expected = sum(int(w["expected_frame_count"]) for w in windows)

    log.info(
        "frame-extract-plan: windows planned",
        extra={
            "asset_id": asset_id,
            "duration_seconds": duration,
            "fps": fps,
            "window_seconds": window_seconds,
            "window_count": len(windows),
            "expected_frame_count": total_expected,
        },
    )

    return NodeOutput(
        data={
            # The map items.
            "windows": windows,
            "window_count": len(windows),
            # What `shot-plan` lists, and what every window writes into.
            "frames_prefix": f"s3://{bucket}/{prefix}/",
            # What `shot-plan` takes as `sourceFps` — the rate the frames REPRESENT.
            "extracted_fps": fps,
            # The same rate as an INTERVAL, because that is the unit `face-plan` wants
            # (`frameIntervalSec`, which it multiplies by a frame's ordinal to get its
            # timestamp). Emitted rather than left to the template because a rate and an
            # interval configured separately are two values that must agree: extract at
            # 4 fps while the consumer believes the frames are 1 s apart and every
            # appearance lands at four times its real timestamp, with nothing failing.
            # One producer, one number, derived here from the rate actually used.
            "frame_interval_seconds": 1.0 / fps,
            # The other two halves of the ADDRESSING contract, published for exactly the
            # reason above. A consumer that reconstructs a time -> ordinal map needs the
            # window pitch and the per-window margin as well as the rate: the ordinal of a
            # frame at time t is
            #
            #     k       = floor(t / window_seconds)
            #     first   = floor(k * window_seconds * fps) + k * ordinal_margin
            #     ordinal = first + 1 + floor((t - k * window_seconds) * fps)
            #
            # which is `build_windows` and `extract-frames`' `-start_number` read backwards.
            # Emitted rather than left to the template because a consumer holding its own
            # copy of the margin is a second place it can drift, and drift does not fail —
            # it addresses a reserved gap or a frame from earlier in the programme.
            "window_seconds": window_seconds,
            "ordinal_margin": ORDINAL_MARGIN,
            "expected_frame_count": total_expected,
            "duration_seconds": duration,
            "asset_id": asset_id,
            "source_uri": source_uri,
            # Reported for the same reason `extract-frames` reports it: an operator should be
            # able to see from the run whether the boundaries downstream are trustworthy.
            "grid_is_calibrated": fps >= DEFAULT_FPS,
        }
    )
