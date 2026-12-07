"""smart-crop-analyze 1.0.0 — Elemental Inference's crop choices as reviewable drafts.

For a video (or a moment of one), run one small MediaConvert ``SMART_CROP`` job, read the
region-of-interest centres Elemental Inference produces for it, and save a DRAFT crop plan
per requested ratio to ``reframe.crop.<ratio>`` — one span per shot (or per run of similar
framing), each with the largest box of the ratio centred on where the subject spends the
span. A person then reviews, adjusts and approves the draft in Reframe mode, and renders it.

Every ratio shares one analysis job: the feed's centres do not depend on the output shape,
so asking for 9:16 and 4:5 costs one inference pass. Smart crop supports vertical and
square outputs only, so landscape ratios are refused before anything runs.

The node writes nothing itself (metadata writes belong to ``update-asset-metadata``, so
every write is visible in the pipeline and governed by the lane's owner): it returns the
write-ready items per ratio under ``lanes.<key>``, and the pipeline wires one
``update-asset-metadata`` step per preset lane with ``publishMode: propose``, so each draft
lands as a candidate whatever the lane's write mode. Inference proposes, a person approves.
Custom ratios are not drafted here, because a pipeline's write targets are fixed when it is
saved; draft those in Reframe mode.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from dataclasses import dataclass
from fractions import Fraction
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
    sys.path.insert(0, _layer_path)

from analysis import derive_spans, parse_centre_items, spans_to_items  # noqa: E402
from inference_capture import (  # noqa: E402
    AnalysisJobFailed,
    TrackLost,
    build_analysis_job,
    capture_track,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)
from source_resolver import resolve_source  # noqa: E402

#: Where MediaConvert Smart features exist (AWS docs, MediaConvert + Elemental Inference).
SMART_CROP_REGIONS = frozenset(
    {"us-east-1", "us-west-2", "eu-west-1", "ap-south-1", "ap-southeast-2"}
)

#: Presets that smart crop supports (width <= height), lane key → ratio.
PRESETS: dict[str, Fraction] = {
    "9x16": Fraction(9, 16),
    "4x5": Fraction(4, 5),
    "3x4": Fraction(3, 4),
    "1x1": Fraction(1, 1),
    "2x3": Fraction(2, 3),
}

logger = logging.getLogger(__name__)

#: Leave this much of the Lambda's time for deriving and writing the drafts.
_WRITE_BUDGET_SECONDS = 60


@dataclass(frozen=True)
class _InputConfig:
    source_mode: str = "upstream"
    asset_rendition: str = "original"


def normalize_ratio(raw: str) -> tuple[str, Fraction]:
    """``(lane_key, ratio)`` for a preset in any W:H spelling (``18:32`` is ``9x16``)."""
    text = "".join(str(raw).split()).lower().replace(":", "x").replace("/", "x")
    if text in PRESETS:
        return text, PRESETS[text]
    parts = text.split("x")
    if len(parts) != 2 or not all(p.isdigit() for p in parts) or "0" in (parts[0], parts[1]):
        raise ValueError(f"aspect ratio {raw!r} is not W:H with whole numbers, such as 9:16")
    ratio = Fraction(int(parts[0]), int(parts[1]))
    for key, preset in PRESETS.items():
        if preset == ratio:
            return key, preset
    if ratio > 1:
        raise ValueError(f"smart crop needs width <= height; {raw} is landscape")
    raise ValueError(
        f"{raw} is not a preset this node drafts ({', '.join(PRESETS)}); draft custom ratios "
        "in Reframe mode"
    )


def _ratios(config: dict[str, Any]) -> list[tuple[str, Fraction]]:
    raw: list[str] = []
    value = config.get("aspect_ratios")
    if isinstance(value, str):
        raw.extend(p.strip() for p in value.replace(";", ",").split(",") if p.strip())
    elif isinstance(value, list):
        raw.extend(str(p) for p in value if str(p).strip())
    if not raw:
        raw = ["9x16"]
    out: dict[str, Fraction] = {}
    for item in raw:
        key, ratio = normalize_ratio(item)
        out.setdefault(key, ratio)
    return list(out.items())


def _video_facts(data: dict[str, Any]) -> tuple[int, int, float, int]:
    """``(width, height, fps, duration_ms)`` from the upstream source-media-info payload."""
    technical = data.get("technical") if isinstance(data.get("technical"), dict) else data
    video = technical.get("video") if isinstance(technical, dict) else None
    track = (
        video[0] if isinstance(video, list) and video else video if isinstance(video, dict) else {}
    )
    general = (technical or {}).get("general") or data.get("general") or {}
    try:
        width = int(track.get("width") or 0)
        height = int(track.get("height") or 0)
        fps = float(
            track.get("frameRate") or track.get("frame_rate") or general.get("frame_rate") or 0
        )
        duration = float(general.get("duration_seconds") or track.get("duration") or 0)
    except (TypeError, ValueError):
        width = height = 0
        fps = duration = 0.0
    rotation = str(track.get("rotation") or "").strip()
    try:
        if rotation and abs(float(rotation)) % 180 == 90:
            width, height = height, width
    except ValueError:
        pass
    return width, height, fps, int(duration * 1000)


def _rate(fps: float) -> Fraction:
    for nominal in (24, 30, 48, 60, 120):
        if abs(fps - nominal * 1000 / 1001) < 0.01:
            return Fraction(nominal * 1000, 1001)
    return Fraction(fps).limit_denominator(1000)


def _shot_cuts(ctx: NodeContext, asset_id: str, start_ms: int, end_ms: int, log) -> list[int]:
    accessor = getattr(ctx, "assets", None)
    if accessor is None:
        return []
    try:
        rows = accessor.list_segments(asset_id, "video.shots", alias="production")
    except Exception as exc:  # noqa: BLE001 - shots are an improvement, not a requirement
        log.info("No shot lane; using framing windows", extra={"reason": str(exc)[:200]})
        return []
    cuts = sorted(
        {int(r.get("startMs", r.get("start_ms", 0)) or 0) for r in rows}
        | {int(r.get("endMs", r.get("end_ms", 0)) or 0) for r in rows}
    )
    return [c for c in cuts if start_ms < c < end_ms]


def _clip_window(ctx: NodeContext, config: dict[str, Any]) -> tuple[int, int] | None:
    if not config.get("clip_to_subject_segment", True):
        return None
    subject = getattr(ctx, "subject", None)
    if subject is None or not getattr(subject, "segment", None):
        return None
    return subject.segment_window_ms()


def _timecode(ms: int, fps: float) -> str:
    rate = _rate(fps)
    nominal = max(1, -(-rate.numerator // rate.denominator))
    frames = int(Fraction(ms) * rate / 1000)
    seconds, ff = divmod(frames, nominal)
    minutes, ss = divmod(seconds, 60)
    hh, mm = divmod(minutes, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data or {}

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""
    if region and region not in SMART_CROP_REGIONS:
        raise NodePermanentError(
            f"Elemental Inference smart crop is not available in {region}; supported: "
            f"{', '.join(sorted(SMART_CROP_REGIONS))}"
        )
    try:
        ratios = _ratios(config)
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from exc

    try:
        source = resolve_source(ctx, inputs, _InputConfig())  # type: ignore[arg-type]
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from exc
    asset_id = (
        data.get("asset_id") or data.get("assetId") or config.get("asset_id") or source.asset_id
    )
    if not asset_id:
        raise NodePermanentError("smart-crop-analyze needs the asset id to save its drafts")

    width, height, fps, duration_ms = _video_facts(data)
    if not (width and height and fps and duration_ms):
        raise NodePermanentError(
            "smart-crop-analyze needs the source size, frame rate and duration; run "
            "source-media-info before it"
        )
    window = _clip_window(ctx, config)
    start_ms, end_ms = window if window else (0, duration_ms)
    analysed_ms = end_ms - start_ms
    max_seconds = float(config.get("max_duration_seconds") or 600)
    if analysed_ms > max_seconds * 1000:
        raise NodePermanentError(
            f"smart-crop-analyze reads the track within one run and is limited to "
            f"{max_seconds:.0f} s; this range is {analysed_ms / 1000:.0f} s. Analyse a moment "
            "of the video instead."
        )

    role = os.environ.get("MEDIACONVERT_EXECUTION_ROLE_ARN", "")
    queue = os.environ.get("MEDIACONVERT_QUEUE_ARN", "")
    if not role:
        raise NodePermanentError("MEDIACONVERT_EXECUTION_ROLE_ARN is not configured")
    destination = (
        f"s3://{ctx.data_bucket}/{ctx.execution_prefix}nodes/{ctx.instance_id}/smart-crop/"
    )
    clip = (
        {
            "StartTimecode": _timecode(start_ms, fps),
            "EndTimecode": _timecode(max(start_ms, end_ms - 1), fps),
        }
        if window
        else None
    )
    tags = {
        "tenant_id": str(ctx.tenant_id or ""),
        "pipeline_id": str(ctx.pipeline_id or ""),
        "execution_id": str(ctx.execution_id or ""),
        "purpose": "smart-crop-analysis",
    }

    import boto3

    mediaconvert = boto3.client("mediaconvert")
    inference = boto3.client("elementalinference")
    budget = float(config.get("read_budget_seconds") or 780) - _WRITE_BUDGET_SECONDS
    deadline = time.monotonic() + max(30.0, budget)

    track = None
    attempts: list[str] = []
    for slow in (False, True):
        request = build_analysis_job(
            source_uri=source.s3_uri,
            role_arn=role,
            queue_arn=queue,
            destination=destination,
            clip=clip,
            tags=tags,
            slow=slow,
        )
        try:
            job_id = mediaconvert.create_job(**request)["Job"]["Id"]
        except Exception as exc:  # noqa: BLE001 - surfaced as retryable with the cause
            raise NodeTransientError(f"MediaConvert CreateJob failed: {exc}") from exc
        log.info("Smart crop analysis job submitted", extra={"job_id": job_id, "slow": slow})
        try:
            track = capture_track(
                mediaconvert=mediaconvert,
                inference=inference,
                job_id=job_id,
                duration_ms=analysed_ms,
                frame_rate=_rate(fps),
                http=ctx.http,
                deadline=deadline,
            )
            break
        except TrackLost as exc:
            attempts.append(str(exc))
            log.info("Track lost, retrying with a slower job", extra={"reason": str(exc)})
        except AnalysisJobFailed as exc:
            raise NodePermanentError(str(exc)) from exc
        except TimeoutError as exc:
            raise NodeTransientError(str(exc)) from exc
    if track is None:
        raise NodeTransientError(
            "Elemental Inference's track could not be read before the analysis job ended: "
            + " | ".join(attempts)
        )

    points = parse_centre_items(track.items)
    # Feed time is the analysed input's own timeline; a moment's track starts at 0.
    if points and window and points[0].t_ms < start_ms - 1000:
        points = [type(p)(t_ms=p.t_ms + start_ms, x=p.x, y=p.y) for p in points]
    cuts = _shot_cuts(ctx, asset_id, start_ms, end_ms, log) if config.get("use_shots", True) else []
    window_ms = int(float(config.get("window_seconds") or 2) * 1000)
    spans = derive_spans(
        points, start_ms=start_ms, end_ms=end_ms, cuts_ms=cuts, window_ms=window_ms
    )

    lanes: dict[str, list[dict[str, Any]]] = {key: [] for key in PRESETS}
    drafts: list[dict[str, Any]] = []
    for key, ratio in ratios:
        items = spans_to_items(spans, ratio=ratio, source_width=width, source_height=height)
        lanes[key] = items
        drafts.append(
            {"aspect_ratio": key, "namespace": f"reframe.crop.{key}", "span_count": len(items)}
        )
    log.info("Smart crop drafts derived", extra={"drafts": drafts, "reads": track.reads})
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "drafts": drafts,
            # Every preset key is present (empty when not requested), so each writer step
            # can point at a fixed path and skip an empty lane.
            "lanes": lanes,
            "span_source": "shots" if cuts else "windows",
            "centre_count": len(points),
            "feed_arn": track.feed_arn,
            "preview_prefix": destination,
        }
    )
