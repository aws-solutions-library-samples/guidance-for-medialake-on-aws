"""Main handler for the mediaconvert-submit 2.4+ pipeline node.

2.x models a real transcode job: a structured ``outputs[]`` ladder
(1–10 outputs, each a ``proxy_video`` rendition, a ``frame_sequence``,
an audio-only ``audio_stem`` (2.1.0), or a ``reframed_video`` at another
aspect ratio (2.4.0, see ``reframe.py``)) producing multiple outputs per
run, each ``proxy_video``/``frame_sequence``/``audio_stem`` registered as
its own Representation. ``reframed_video`` outputs
are NEVER registered here: the completion leg reports them in a
structured ``outputs[]`` and the ``register-renditions`` node decides
whether they become representations of the parent asset or new derived
assets. NOTE: MediaConvert conforms every output of a job to the
job's video timeline (verified live) — the ``audio_stem`` kind does NOT
preserve audio that outlives the video track; see config_model.py.

The handler runs in one of two legs, selected by the input payload:

* **Submit leg** (default): resolve the source, build one MediaConvert
  ``CreateJob`` whose OutputGroups are derived from ``outputs[]``,
  submit with a deterministic ``ClientRequestToken``, and return a
  ``job_handle`` carrying the per-output ``output_plan`` so the
  completion leg (and the async router) never re-derives destinations.
  Completion is awaited on the node's existing async path
  (``wait-for-async-job``) — untouched by this story.

* **Completion leg**: when the upstream payload is a terminal async
  completion (``job_handle`` + ``terminal_status``), each
  ``proxy_video`` output registers as its **own Representation** via
  ``ctx.assets.register_representation()`` and each ``frame_sequence``
  registers as one ``frame_sequence`` component — all stamped
  ``producedBy.nodeRunId`` by the accessor.

Failure modes classify onto the contract error classes:
``NodeTransientError`` for retryable service errors,
``NodePermanentError`` for config rejection, ``NodeThrottledError`` for
quota. ``dry_run: true`` short-circuits before submission with a
structured summary output, preserved from 1.x behavior.

"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import sys
from datetime import UTC, datetime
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

from bitstream_repair import find_pps_patches, write_repaired_copy  # noqa: E402
from config_model import MediaConvertSubmitConfigV2  # noqa: E402
from crop_plan_ref import CropPlanRef, crop_lane_namespace, framing_from_lane_rows  # noqa: E402
from job_builder import build_job_settings, build_output_plan, clip_timecodes  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
    node_handler,
)
from reframe import SMART_CROP_REGIONS, plan_spans  # noqa: E402
from registration import (  # noqa: E402
    describe_reframed_outputs,
    register_output_representations,
)
from source_resolver import resolve_source  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Canvas-cosmetic config keys every pipeline body carries on node
# configurations; excluded from strict config validation.
PRESENTATION_KEYS = frozenset({"label"})

# Journal event names
JOURNAL_REQUEST_SNAPSHOTTED = "MEDIACONVERT_REQUEST_SNAPSHOTTED"
JOURNAL_JOB_SUBMITTED = "MEDIACONVERT_JOB_SUBMITTED"
JOURNAL_SUBMIT_FAILED = "MEDIACONVERT_SUBMIT_FAILED"
JOURNAL_REPRESENTATIONS_REGISTERED = "MEDIACONVERT_REPRESENTATIONS_REGISTERED"
JOURNAL_SOURCE_REPAIRED = "MEDIACONVERT_SOURCE_REPAIRED"

# botocore error codes → contract error classes for MediaConvert calls.
_THROTTLE_CODES = frozenset(
    {
        "ThrottlingException",
        "Throttling",
        "TooManyRequestsException",
        "RequestLimitExceeded",
        "LimitExceededException",
    }
)
_PERMANENT_CODES = frozenset(
    {
        "BadRequestException",
        "ValidationException",
        "NotFoundException",
        "ForbiddenException",
        "ConflictException",
    }
)
_TRANSIENT_CODES = frozenset(
    {
        "InternalServerErrorException",
        "InternalServiceException",
        "ServiceUnavailable",
        "ServiceUnavailableException",
        "InternalError",
        "InternalServerError",
    }
)


def source_has_audio(data: dict) -> bool:
    """Whether the upstream payload says the source has an audio stream.

    Reads the shapes ``video-media-info`` emits — a ``technical`` block (and
    top-level mirror) with an ``audio`` track list and a
    ``general.audio_track_count``. Returns True when the payload carries no
    stream information at all: only an explicit "no audio" may change the
    job we build, never missing metadata.
    """
    for scope in (data.get("technical"), data):
        if not isinstance(scope, dict):
            continue
        audio_tracks = scope.get("audio")
        if isinstance(audio_tracks, list):
            return len(audio_tracks) > 0
        general = scope.get("general")
        if isinstance(general, dict):
            count = general.get("audio_track_count")
            if isinstance(count, (int, float)):
                return count > 0
    return True


def source_dimensions(data: dict) -> tuple[int, int] | None:
    """``(width, height)`` of the first video track from the upstream media-info payload.

    Reads the ``source-media-info`` shape (``technical.video[0]`` / ``video[0]``
    with ``width``/``height``) and, for sources recorded with a 90/270° rotation
    flag, swaps the two so the *displayed* geometry drives the crop maths.
    ``None`` when the payload carries no dimensions.
    """
    for scope in (data.get("technical"), data):
        if not isinstance(scope, dict):
            continue
        video = scope.get("video")
        tracks = video if isinstance(video, list) else [video] if isinstance(video, dict) else []
        for track in tracks:
            if not isinstance(track, dict):
                continue
            try:
                width = int(track.get("width") or 0)
                height = int(track.get("height") or 0)
            except (TypeError, ValueError):
                continue
            if width > 0 and height > 0:
                rotation = str(track.get("rotation") or "").strip()
                try:
                    if abs(float(rotation)) % 180 == 90:
                        width, height = height, width
                except ValueError:
                    pass
                return width, height
    return None


def source_frame_rate(data: dict) -> float | None:
    """``frameRate`` of the first video track from the upstream media-info payload."""
    for scope in (data.get("technical"), data):
        if not isinstance(scope, dict):
            continue
        video = scope.get("video")
        tracks = video if isinstance(video, list) else [video] if isinstance(video, dict) else []
        for track in tracks:
            if not isinstance(track, dict):
                continue
            try:
                rate = float(track.get("frameRate") or track.get("frame_rate") or 0)
            except (TypeError, ValueError):
                continue
            if rate > 0:
                return rate
    return None


def _resolve_spans(
    ctx: NodeContext,
    inputs: NodeInput,
    config: MediaConvertSubmitConfigV2,
    clip: dict[str, Any] | None,
    log,
) -> list[dict[str, Any]] | None:
    """The stitched-render spans of a multi-box crop plan, or ``None`` (2.6.0).

    The render window is the subject segment's (``clip``) or the whole file. Spans
    are snapped to whole frames once, at the source frame rate, so they tile the
    window with no frame repeated or dropped.
    """
    output = config.stitched_plan_output
    if output is None:
        return None
    frame_rate = (
        config.input.clip_frame_rate
        or source_frame_rate(inputs.data or {})
        or (clip or {}).get("frame_rate")
    )
    if not frame_rate:
        subject = getattr(ctx, "subject", None)
        frame_rate = _source_frame_rate(ctx, subject) if subject is not None else None
    if not frame_rate:
        msg = (
            "A crop plan with several boxes needs the source frame rate to cut its spans. "
            "Set input.clip_frame_rate or run source-media-info first."
        )
        raise NodePermanentError(msg)
    window_start = clip["start_ms"] if clip else 0
    window_end = clip["end_ms"] if clip else None
    try:
        spans = plan_spans(
            output.framing,  # type: ignore[arg-type]
            window_start_ms=window_start,
            window_end_ms=window_end,
            frame_rate=frame_rate,
        )
    except ValueError as exc:
        raise NodePermanentError(f"output {output.name or output.aspect_ratio!r}: {exc}") from exc
    for span in spans:
        span["frame_rate"] = frame_rate
    log.info(
        "Stitching the crop plan",
        extra={
            "span_count": len(spans),
            "frame_rate": frame_rate,
            "window_ms": [window_start, window_end],
            "execution_id": ctx.execution_id,
        },
    )
    return spans


def _check_smart_crop_region(config: MediaConvertSubmitConfigV2) -> None:
    """Smart features exist in five regions; elsewhere fail at submit with the reason."""
    if not config.uses_smart_crop:
        return
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""
    if region and region not in SMART_CROP_REGIONS:
        msg = (
            f"framing 'smart_crop' (Elemental Inference) is not available in {region}. "
            f"Supported regions: {', '.join(sorted(SMART_CROP_REGIONS))}. "
            "Use center_crop or letterbox in this deployment."
        )
        raise NodePermanentError(msg)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Submit a multi-output MediaConvert job or finalize its outputs.

    Args:
        ctx: Node execution context with pipeline identity and helpers.
        inputs: Node input payload from the upstream node (source video
            data on the submit leg; async terminal completion payload on
            the completion leg).

    Returns:
        NodeOutput containing the ``job_handle`` (submit leg) or the
        per-output ``representations`` summary (completion leg).
    """
    log = ctx.logger if ctx.logger else logger

    # 1. Validate config (raises NodeContractError via ValidationError alias).
    # Presentation-only keys (canvas cosmetics like ``label``) ride along in
    # every pipeline body's node configuration but are not part of the
    # transcode contract — strip them before strict (extra="forbid")
    # validation instead of failing the execution.
    config_input = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    data = inputs.data or {}
    if not _is_completion_payload(data):
        # 2.7.0: a stored crop plan replaces the ratio list and framing it names.
        config_input = _resolve_crop_plan_ref(ctx, data, config_input, log)
    try:
        config = MediaConvertSubmitConfigV2(**config_input)
    except ValueError as exc:
        # A reframe block fed from trigger input can be wrong at run time (an unknown
        # ratio, smart crop on a landscape ratio): say so once, permanently.
        raise NodePermanentError(f"Invalid mediaconvert-submit configuration: {exc}") from exc

    # 2. Leg selection: a terminal async completion payload means we are
    # running after wait-for-async-job — register the produced outputs.
    if _is_completion_payload(data):
        return _handle_completion(ctx, data, log)

    return _handle_submit(ctx, inputs, config, log)


def _resolve_crop_plan_ref(
    ctx: NodeContext, data: dict, config_input: dict[str, Any], log
) -> dict[str, Any]:
    """Replace ``reframe.crop_plan_ref`` with the framing of the plan it names.

    A ``version`` renders exactly that saved version, read through the Asset Service
    (2.7.0). ``spans`` (2.8.0) render the plan as the editor sent it, saved or not. Any
    failure is permanent and named: a plan that cannot be read must not silently fall
    back to a centre crop.
    """
    reframe = config_input.get("reframe")
    if not isinstance(reframe, dict):
        return config_input
    raw = reframe.get("crop_plan_ref")
    if isinstance(raw, str):
        raw = raw.strip()
        if raw:
            try:
                raw = json.loads(raw)
            except ValueError as exc:
                raise NodePermanentError(f"reframe.crop_plan_ref is not JSON: {exc}") from exc
    if raw in (None, "", {}):
        return {**config_input, "reframe": {**reframe, "crop_plan_ref": None}}
    try:
        ref = CropPlanRef.model_validate(raw)
        namespace = crop_lane_namespace(ref.aspect_ratio, ref.plan_name)
    except ValueError as exc:
        raise NodePermanentError(f"Invalid reframe.crop_plan_ref: {exc}") from exc
    if ref.spans is not None:
        # 2.8.0: the editor's plan as it is on screen, saved or not. Nothing is read.
        rows = ref.spans
        what = f"Unsaved crop plan for {namespace}"
    else:
        rows = _read_lane_version(ctx, data, config_input, namespace, ref.version)
        what = f"Crop plan {namespace} version {ref.version}"
    try:
        framing = framing_from_lane_rows(
            rows,
            aspect_ratio=ref.aspect_ratio,
            smart_crop_when_unedited=ref.smart_crop_when_unedited,
        )
    except (ValueError, TypeError) as exc:
        raise NodePermanentError(f"{what}: {exc}") from exc
    log.info(
        "Rendering a crop plan",
        extra={
            "namespace": namespace,
            "version": ref.version,
            "unsaved": ref.spans is not None,
            "span_count": len(rows),
            "framing": framing.get("kind"),
            "execution_id": ctx.execution_id,
        },
    )
    if framing.get("kind") == "crop_plan":
        # Recorded on the rendition (technical.reframe.framing): which plan it came from,
        # so a render of an unsaved plan can still be traced and repeated.
        framing = {
            **framing,
            "plan_namespace": namespace,
            "plan_name": (ref.plan_name or "").strip(),
            "plan_version": ref.version,
        }
    resolved = {
        **reframe,
        "aspect_ratios": [ref.aspect_ratio],
        "custom_aspect_ratios": [],
        "framing": framing,
        "crop_plan_ref": None,
    }
    return {**config_input, "reframe": resolved}


def _read_lane_version(
    ctx: NodeContext,
    data: dict,
    config_input: dict[str, Any],
    namespace: str,
    version: int,
) -> list[dict[str, Any]]:
    """The rows of one saved version of a crop lane, read through the Asset Service."""
    subject = getattr(ctx, "subject", None)
    asset_id = (
        data.get("asset_id")
        or data.get("assetId")
        or config_input.get("asset_id")
        or getattr(subject, "asset_id", "")
        or ""
    )
    accessor = getattr(ctx, "assets", None)
    if not asset_id or accessor is None:
        raise NodePermanentError(
            "reframe.crop_plan_ref needs the asset id and the Asset Service accessor to read "
            f"{namespace} version {version}"
        )
    try:
        rows = accessor.list_segments(asset_id, namespace, version=version)
    except Exception as exc:  # noqa: BLE001 - re-raised as transient with the cause named
        raise NodeTransientError(
            f"Could not read crop plan {namespace} version {version}: {exc}"
        ) from exc
    if not rows:
        raise NodePermanentError(
            f"Crop plan {namespace} version {version} does not exist on asset {asset_id}"
        )
    return rows


def _is_completion_payload(data: dict) -> bool:
    """True when the upstream payload is a terminal async completion."""
    return bool(data.get("job_handle")) and bool(data.get("terminal_status"))


# ---------------------------------------------------------------------------
# Submit leg
# ---------------------------------------------------------------------------


def _handle_submit(
    ctx: NodeContext,
    inputs: NodeInput,
    config: MediaConvertSubmitConfigV2,
    log,
) -> NodeOutput:
    """Build and submit one CreateJob with N output groups from outputs[]."""
    # Resolve the source video.
    source = resolve_source(ctx, inputs, config.input)
    log.info(
        "Source resolved",
        extra={
            "source_uri": source.s3_uri,
            "source_mode": config.input.source_mode,
            "output_count": len(config.outputs),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # Video-only sources (silent clips, screen recordings) are normal
    # content: a job that references audio on them fails outright, so the
    # job is built without audio when the upstream media-info metadata says
    # there is none. Unknown → assume audio (previous behavior).
    has_audio = source_has_audio(inputs.data or {})
    if not has_audio:
        log.info(
            "Source has no audio stream — building job without audio "
            "(no AudioSelectors/AudioDescriptions/PadVideo; audio_stem "
            "outputs skipped)",
            extra={
                "source_uri": source.s3_uri,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    _check_smart_crop_region(config)

    # Per-output destination plan under this node run's execution prefix.
    output_bucket, base_prefix = _resolve_output_location(ctx, source)

    # 2.8.1: a source whose H.264 parameter sets MediaConvert cannot decode is transcoded
    # from a repaired copy. ``source`` stays the original everywhere else (lineage, the
    # handle, the snapshot); only the job's FileInput reads the copy.
    job_source, repair = (source, None) if config.dry_run else _repaired_source(ctx, source, log)
    dimensions = source_dimensions(inputs.data or {})
    if config.reframed_video_outputs:
        log.info(
            "Reframing outputs",
            extra={
                "ratios": [o.aspect_ratio for o in config.reframed_video_outputs],
                "framing": [o.framing.kind for o in config.reframed_video_outputs],
                "source_dimensions": dimensions,
                "acceleration_mode": config.effective_acceleration_mode,
                "execution_id": ctx.execution_id,
            },
        )
    try:
        output_plan = build_output_plan(
            output_bucket,
            base_prefix,
            config,
            has_audio=has_audio,
            source_dimensions=dimensions,
        )
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from exc

    # 2.3.0: an asset-segment subject cuts the input to its window.
    clip = _resolve_clip(ctx, source, config, log)
    # 2.6.0: a multi-box crop plan renders as one input per span.
    spans = _resolve_spans(ctx, inputs, config, clip, log)
    if spans:
        for entry in output_plan:
            if entry.get("stitched"):
                entry["spans"] = [
                    {k: span[k] for k in ("t_ms", "start_frame", "end_frame", "crop")}
                    for span in spans
                ]

    # Build the CreateJob request (one OutputGroup per ladder entry).
    job_settings = build_job_settings(
        job_source, output_plan, config, ctx, has_audio=has_audio, clip=clip, spans=spans
    )

    # Deterministic idempotency key → MediaConvert ClientRequestToken
    # (API-level 48h idempotency on Lambda retries).
    idempotency_key = _compute_idempotency_key(ctx.execution_id, ctx.instance_id, ctx.config)

    # Write request_snapshot.json BEFORE the API call (crash recovery /
    # post-mortem, carried from 1.x).
    snapshot_uri = _write_request_snapshot(ctx, source, job_settings, output_plan, idempotency_key)
    log.info(
        JOURNAL_REQUEST_SNAPSHOTTED,
        extra={
            "journal_event": JOURNAL_REQUEST_SNAPSHOTTED,
            "snapshot_uri": snapshot_uri,
            "idempotency_key": idempotency_key,
            "source_uri": source.s3_uri,
            "output_count": len(output_plan),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "instance_id": ctx.instance_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    source_basename = _basename_without_extension(source.filename)
    input_data = inputs.data or {}
    # The completion leg REFUSES to register representations without an owning
    # asset, so this is resolved from every avenue rather than just the upstream
    # payload: a trigger envelope spells it 'assetId', a node output spells it
    # 'asset_id', and a run started from a trigger has it only on the subject.
    handle_metadata = {
        "source_asset_id": (
            input_data.get("asset_id")
            or input_data.get("assetId")
            or ctx.config.get("asset_id", "")
            or source.asset_id
        ),
        "source_representation_id": input_data.get("representation_id")
        or ctx.config.get("representation_id", ""),
        "source_uri": source.s3_uri,
        "source_basename": source_basename,
        "output_plan": output_plan,
        "register_outputs": config.register_outputs,
        **({"clip": clip} if clip else {}),
        **({"repaired_source": repair} if repair else {}),
    }

    # dry_run short-circuits before submission with a structured summary.
    if config.dry_run:
        log.info(
            "Dry run mode - skipping MediaConvert API call",
            extra={
                "dry_run": True,
                "output_count": len(output_plan),
                "tenant_id": ctx.tenant_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "event_source": "aws.mediaconvert",
                "job_id": "dry-run-mock-job-id",
                "metadata": {
                    **handle_metadata,
                    "dry_run": True,
                    "job_settings_valid": True,
                    "output_summary": [
                        {
                            "index": entry["index"],
                            "kind": entry["kind"],
                            "name": entry["name"],
                            "output_prefix": entry["output_prefix"],
                        }
                        for entry in output_plan
                    ],
                },
            }
        )

    # Submit, classifying failures onto the contract error classes.
    try:
        response = _create_job(job_settings, idempotency_key)
    except Exception as exc:  # noqa: BLE001 — classified below
        error = _classify_mediaconvert_error(exc)
        log.error(
            JOURNAL_SUBMIT_FAILED,
            extra={
                "journal_event": JOURNAL_SUBMIT_FAILED,
                "error": str(exc),
                "error_class": type(error).__name__,
                "source_uri": source.s3_uri,
                "idempotency_key": idempotency_key,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "instance_id": ctx.instance_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        raise error from exc

    job = response["Job"]
    job_handle = {
        "event_source": "aws.mediaconvert",
        "job_id": job["Id"],
        "metadata": {
            **handle_metadata,
            "job_arn": job.get("Arn", ""),
        },
    }

    log.info(
        JOURNAL_JOB_SUBMITTED,
        extra={
            "journal_event": JOURNAL_JOB_SUBMITTED,
            "job_id": job_handle["job_id"],
            "job_arn": job_handle["metadata"]["job_arn"],
            "source_uri": source.s3_uri,
            "idempotency_key": idempotency_key,
            "output_count": len(output_plan),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "instance_id": ctx.instance_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(data=job_handle)


# ---------------------------------------------------------------------------
# Completion leg
# ---------------------------------------------------------------------------


def _handle_completion(ctx: NodeContext, data: dict, log) -> NodeOutput:
    """Register per-output Representations from a terminal completion."""
    terminal_status = str(data.get("terminal_status", "")).upper()
    job_handle = data.get("job_handle") or {}
    metadata = job_handle.get("metadata") or {}

    if terminal_status not in ("COMPLETE", "COMPLETED", "SUCCEEDED", "SUCCESS"):
        msg = (
            f"MediaConvert job {job_handle.get('job_id', '')!r} terminated "
            f"with status {terminal_status!r}; cannot register outputs."
        )
        raise NodePermanentError(msg)

    output_plan = metadata.get("output_plan") or []
    if not output_plan:
        msg = (
            "Completion payload is missing job_handle.metadata.output_plan — "
            "was the job submitted by mediaconvert-submit 2.x?"
        )
        raise NodePermanentError(msg)

    source_asset_id = data.get("source_asset_id") or metadata.get("source_asset_id", "")
    if not source_asset_id:
        msg = (
            "Completion payload is missing source_asset_id; cannot register "
            "Representations without the owning asset."
        )
        raise NodePermanentError(msg)

    actual_paths = _collect_output_paths(data)
    source_basename = metadata.get("source_basename", "")

    # 2.4.0: reframed renditions are described, never registered here.
    reframed = describe_reframed_outputs(
        output_plan,
        source_basename=source_basename,
        actual_output_paths=actual_paths,
    )
    registrable_plan = [e for e in output_plan if e.get("kind") != "reframed_video"]
    common: dict = {
        "job_id": job_handle.get("job_id", ""),
        "asset_id": source_asset_id,
        "source_asset_id": source_asset_id,
        "source_representation_id": metadata.get("source_representation_id", ""),
        "outputs": reframed,
        "output_count": len(reframed),
        **({"clip": metadata["clip"]} if metadata.get("clip") else {}),
    }

    if not registrable_plan:
        log.info(
            "Reframed outputs written",
            extra={
                "job_id": job_handle.get("job_id", ""),
                "asset_id": source_asset_id,
                "output_count": len(reframed),
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(data={**common, "representations": [], "representation_count": 0})

    if metadata.get("register_outputs") is False:
        # 2.3.0: report the written files instead of registering them as
        # representations of the source asset (a segment clip is not a proxy of it).
        log.info(
            "Outputs written; registration disabled for this node",
            extra={
                "job_id": job_handle.get("job_id", ""),
                "asset_id": source_asset_id,
                "output_count": len(actual_paths),
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                **common,
                # 2.3.x shape: the written files as bare URIs (kept for pipelines
                # that read it), beside the 2.4.0 structured ``outputs``.
                "output_paths": actual_paths,
                "representations": [],
                "representation_count": 0,
            }
        )

    registered = register_output_representations(
        ctx,
        output_plan=registrable_plan,
        source_asset_id=source_asset_id,
        source_representation_id=metadata.get("source_representation_id", ""),
        source_basename=source_basename,
        actual_output_paths=actual_paths,
    )

    log.info(
        JOURNAL_REPRESENTATIONS_REGISTERED,
        extra={
            "journal_event": JOURNAL_REPRESENTATIONS_REGISTERED,
            "job_id": job_handle.get("job_id", ""),
            "asset_id": source_asset_id,
            "representation_count": len(registered),
            "representation_ids": [r["representation_id"] for r in registered],
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "instance_id": ctx.instance_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            **common,
            "representations": registered,
            "representation_count": len(registered),
        }
    )


def _resolve_clip(ctx: NodeContext, source, config: MediaConvertSubmitConfigV2, log):
    """The subject segment's window as job timecodes, or ``None`` (2.3.0).

    ``None`` when clipping is off or the subject is a whole asset. A segment with no
    time window (a page or region extent) cannot be clipped and is refused rather
    than silently transcoded whole.
    """
    if not config.input.clip_to_subject_segment:
        return None
    subject = getattr(ctx, "subject", None)
    if subject is None or not getattr(subject, "segment", None):
        return None
    window = subject.segment_window_ms()
    if window is None:
        msg = (
            "clip_to_subject_segment needs a time-range subject; this segment's extent "
            f"is {subject.segment.get('kind')!r}"
        )
        raise NodePermanentError(msg)
    start_ms, end_ms = window
    frame_rate = config.input.clip_frame_rate or _source_frame_rate(ctx, subject)
    if not frame_rate:
        msg = (
            "Cannot clip: the source frame rate is unknown. Set input.clip_frame_rate "
            "or run source-media-info first."
        )
        raise NodePermanentError(msg)
    try:
        clip = clip_timecodes(start_ms, end_ms, frame_rate)
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from exc
    log.info(
        "Clipping input to the subject segment",
        extra={"clip": clip, "source_uri": source.s3_uri, "execution_id": ctx.execution_id},
    )
    return clip


def _source_frame_rate(ctx: NodeContext, subject) -> float | None:
    """``video[0].frameRate`` from the source representation's MediaInfo, if recorded."""
    accessor = getattr(ctx, "assets", None)
    if accessor is None:
        return None
    try:
        representations = accessor.list_representations(subject.asset_id)
    except Exception:  # noqa: BLE001 - absent technical metadata is not fatal here
        return None
    ordered = sorted(
        representations,
        key=lambda r: r.get("representationId") != subject.representation_id,
    )
    for rep in ordered:
        technical = rep.get("technical") or {}
        video = technical.get("video")
        tracks = video if isinstance(video, list) else [video] if isinstance(video, dict) else []
        for track in tracks:
            try:
                rate = float(track.get("frameRate"))
            except (TypeError, ValueError):
                continue
            if rate > 0:
                return rate
    return None


def _repaired_source(ctx: NodeContext, source, log):
    """``(source to transcode, repair record)``: the original and ``None`` unless it needs one.

    Detection never fails the job: an unreadable or unexpected container means the original
    is sent as before. Writing a copy that detection asked for does fail it, retryably, since
    the original would only fail again in MediaConvert.
    """
    if ctx.s3 is None:
        # No storage access in this context (the middleware always provides it on a run).
        return source, None
    client = ctx.s3.client
    try:
        head = client.head_object(Bucket=source.bucket, Key=source.key)
        size = int(head["ContentLength"])
        etag = str(head.get("ETag", ""))
        plan = find_pps_patches(client, source.bucket, source.key, size)
    except Exception as exc:  # noqa: BLE001 - see docstring
        log.warning(
            "Could not inspect the source's parameter sets; submitting it unchanged",
            extra={
                "source_uri": source.s3_uri,
                "error": str(exc),
                "execution_id": ctx.execution_id,
            },
        )
        return source, None
    if not plan.needed:
        return source, None

    bucket = ctx.data_bucket or os.environ.get("MEDIA_ASSETS_BUCKET", "")
    token = hashlib.sha256(f"{source.s3_uri}:{etag}".encode()).hexdigest()[:16]
    key = (
        f"{ctx.execution_prefix.rstrip('/')}/nodes/{ctx.instance_id}/repaired-source/"
        f"{token}/{source.filename}"
    )
    try:
        existing = client.head_object(Bucket=bucket, Key=key)
        reused = (existing.get("Metadata") or {}).get("source-etag") == etag
    except Exception:  # noqa: BLE001 - absent, or unreadable: write it
        reused = False
    if not reused:
        try:
            write_repaired_copy(
                client,
                source_bucket=source.bucket,
                source_key=source.key,
                size=size,
                patches=plan.patches,
                dest_bucket=bucket,
                dest_key=key,
                source_etag=etag,
            )
        except Exception as exc:
            raise NodeTransientError(
                f"Could not write the repaired copy of {source.s3_uri}: {exc}"
            ) from exc
    repaired_uri = f"s3://{bucket}/{key}"
    record = {
        "uri": repaired_uri,
        "reasons": sorted(set(plan.reasons)),
        "patched_offsets": [p.offset for p in plan.patches],
    }
    log.info(
        JOURNAL_SOURCE_REPAIRED,
        extra={
            "journal_event": JOURNAL_SOURCE_REPAIRED,
            "source_uri": source.s3_uri,
            "repaired_uri": repaired_uri,
            "reused": reused,
            "patch_count": len(plan.patches),
            "reasons": record["reasons"],
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return dataclasses.replace(source, s3_uri=repaired_uri, bucket=bucket, key=key), record


def _collect_output_paths(data: dict) -> list[str]:
    """Gather actual output S3 paths from the completion payload.

    Accepts both the router's flattened ``output_paths`` dict (values
    that look like S3 URIs) and a raw terminal event's
    ``outputGroupDetails`` structure when forwarded.
    """
    paths: list[str] = []

    output_paths = data.get("output_paths") or {}
    if isinstance(output_paths, dict):
        for value in output_paths.values():
            if isinstance(value, str) and value.startswith("s3://"):
                paths.append(value)

    detail = data.get("detail") or {}
    for group in detail.get("outputGroupDetails", []) or []:
        for output in group.get("outputDetails", []) or []:
            for path in output.get("outputFilePaths", []) or []:
                if isinstance(path, str) and path.startswith("s3://"):
                    paths.append(path)

    return paths


# ---------------------------------------------------------------------------
# Submission helpers
# ---------------------------------------------------------------------------


def _create_job(job_settings: dict, idempotency_key: str) -> dict:
    """Call MediaConvert CreateJob with the deterministic request token."""
    import boto3

    endpoint_url = os.environ.get("MEDIACONVERT_ENDPOINT_URL", "") or None
    client = boto3.client("mediaconvert", endpoint_url=endpoint_url)
    return client.create_job(**{**job_settings, "ClientRequestToken": idempotency_key})


def _classify_mediaconvert_error(exc: Exception) -> Exception:
    """Map a MediaConvert submission failure onto contract error classes.

    * quota/throttle codes → :class:`NodeThrottledError`
    * 4xx config rejection → :class:`NodePermanentError`
    * 5xx / connection / timeout → :class:`NodeTransientError`
    """
    code = ""
    status = 0
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = (response.get("Error") or {}).get("Code", "") or ""
        status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode", 0) or 0

    if code in _THROTTLE_CODES or status == 429:
        return NodeThrottledError(f"MediaConvert throttled the submission: {exc}")
    if code in _PERMANENT_CODES or 400 <= status < 500:
        return NodePermanentError(f"MediaConvert rejected the job settings: {exc}")
    if code in _TRANSIENT_CODES or status >= 500:
        return NodeTransientError(f"MediaConvert service error: {exc}")
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return NodeTransientError(f"MediaConvert connection failure: {exc}")

    # Unknown shape — assume transient so the platform retry policy applies.
    return NodeTransientError(f"MediaConvert submission failed: {exc}")


def _compute_idempotency_key(execution_id: str, instance_id: str, config: dict) -> str:
    """First 64 hex chars of sha256(execution_id:instance_id:config_hash)."""
    config_json = json.dumps(config, sort_keys=True, separators=(",", ":"))
    config_hash = hashlib.sha256(config_json.encode("utf-8")).hexdigest()
    composite = f"{execution_id}:{instance_id}:{config_hash}"
    return hashlib.sha256(composite.encode("utf-8")).hexdigest()[:64]


def _resolve_output_location(ctx: NodeContext, _source) -> tuple[str, str]:
    """Resolve the (bucket, key prefix) MediaConvert outputs land under.

    Outputs are written to the pipeline data bucket under this node
    run's execution prefix, keeping the transcode working area transient
    (the managed copy + register happens against those keys).
    """
    bucket = ctx.data_bucket or os.environ.get("MEDIA_ASSETS_BUCKET", "")
    if not bucket:
        msg = (
            "Cannot determine output bucket: NodeContext.data_bucket is empty "
            "and MEDIA_ASSETS_BUCKET is not set."
        )
        raise ValueError(msg)
    prefix = f"{ctx.execution_prefix.rstrip('/')}/nodes/{ctx.instance_id}/mediaconvert"
    return bucket, prefix


def _basename_without_extension(filename: str) -> str:
    """Return the file basename MediaConvert uses when naming outputs."""
    if "." in filename:
        return filename.rsplit(".", 1)[0]
    return filename


def _write_request_snapshot(
    ctx: NodeContext,
    source,
    job_settings: dict,
    output_plan: list[dict],
    idempotency_key: str,
) -> str:
    """Write request_snapshot.json under the node's execution prefix."""
    import boto3

    snapshot = {
        "snapshot_type": "mediaconvert_request",
        "node_version": "1.0.0",
        "timestamp": datetime.now(UTC).isoformat(),
        "idempotency_key": idempotency_key,
        "source": {
            "s3_uri": source.s3_uri,
            "bucket": source.bucket,
            "key": source.key,
        },
        "job_settings": job_settings,
        "output_plan": output_plan,
        "config_used": ctx.config,
    }

    s3_key = f"{ctx.execution_prefix.rstrip('/')}/nodes/{ctx.instance_id}/request_snapshot.json"
    client = ctx.s3.client if ctx.s3 is not None else boto3.client("s3")
    client.put_object(
        Bucket=ctx.data_bucket,
        Key=s3_key,
        Body=json.dumps(snapshot, default=str),
        ContentType="application/json",
    )
    return f"s3://{ctx.data_bucket}/{s3_key}"
