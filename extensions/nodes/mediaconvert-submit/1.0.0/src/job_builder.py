"""Job settings builder for the mediaconvert-submit 2.4+ node.

Builds a complete AWS MediaConvert CreateJob API request dict from the
resolved source, the validated ``outputs[]`` ladder, and the execution
context. Unlike 1.x (which flattened the job into exactly one proxy
output group plus an optional frame-capture group), 2.0.0 derives one
output group **per ladder entry** so each rendition gets its own
destination prefix — which is what makes per-output Representation
registration on the completion leg unambiguous.

2.2.0 changes the emitted job settings in two ways, both restoring
behavior the v1 pipeline had and 2.0.0/2.1.0 dropped:

* **Deinterlacing** — every video output group now carries a
  ``VideoPreprocessors.Deinterlacer`` (``Control: NORMAL``, so
  progressive sources pass through untouched). Without it, interlaced
  sources encoded to a "progressive" output kept their field combing.
* **H.264 ``CodecProfile: HIGH``** (was ``MAIN``) — universally
  supported and ~10% more efficient at equal quality.

2.4.0 adds ``reframed_video`` output groups: a fixed ``Width``×``Height`` of
the target aspect ratio with the ``ScalingBehavior`` (``FILL`` / ``FIT`` /
``SMART_CROP``) or an explicit ``Crop`` rectangle that the output's
``framing`` asks for. The job can name a MediaConvert ``Queue`` (needed for
Smart features, whose concurrent-feed limit is a queue setting) and the
acceleration mode is the config's *effective* one (smart crop disables it).

"""

from __future__ import annotations

import os
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from config_model import (
    AudioStemOutput,
    FrameSequenceOutput,
    ProxyVideoOutput,
    ReframedVideoOutput,
    audio_stem_container,
    resolve_name_modifier,
)
from reframe import crop_rectangle, framing_label, target_size

if TYPE_CHECKING:
    from config_model import MediaConvertSubmitConfigV2
    from source_resolver import ResolvedSource

__all__ = [
    "build_job_settings",
    "build_output_plan",
]


#: MediaConvert's output raster limits (CreateJob ``VideoDescription``): each
#: side 32 to 8192 px, and at most 8192x4320 (4320x8192 in portrait).
RASTER_MIN_SIDE = 32
RASTER_MAX_LONG_SIDE = 8192
RASTER_MAX_SHORT_SIDE = 4320


def _raster_fits(width: float, height: float) -> bool:
    long_side, short_side = max(width, height), min(width, height)
    return (
        short_side >= RASTER_MIN_SIDE
        and long_side <= RASTER_MAX_LONG_SIDE
        and short_side <= RASTER_MAX_SHORT_SIDE
    )


def _even_within(value: float, low: int, high: int) -> int:
    return max(low, min(high, int(round(value / 2)) * 2))


def bounded_raster(
    source_dimensions: tuple[int, int] | None,
    *,
    width: int | None = None,
    height: int | None = None,
) -> tuple[int, int] | None:
    """An explicit ``(width, height)`` when the size MediaConvert would derive is out of range.

    An output sets one side (a frame sequence its ``width``, a proxy its ``max_height``)
    and MediaConvert derives the other from the source's shape. For an extreme shape
    the derived side leaves MediaConvert's range and the whole job fails: on a 472x16
    source a 320 px frame is 12 px tall ("Resolution [320 x 12] out of supported
    range") and a 1080 px proxy is 31,860 px wide. Then the output is scaled, keeping
    the source's shape, until it fits; a shape past 256:1 cannot fit both limits and
    is clamped. ``None`` (MediaConvert derives the size, as before) when the derived
    size fits or the source size is unknown.
    """
    if not source_dimensions or (width is None) == (height is None):
        return None
    src_w, src_h = source_dimensions
    if src_w <= 0 or src_h <= 0:
        return None
    if width is not None:
        out_w, out_h = float(width), width * src_h / src_w
    else:
        out_w, out_h = height * src_w / src_h, float(height)  # type: ignore[operator]
    if _raster_fits(out_w, out_h):
        return None
    long_side, short_side = max(out_w, out_h), min(out_w, out_h)
    scale = min(1.0, RASTER_MAX_LONG_SIDE / long_side, RASTER_MAX_SHORT_SIDE / short_side)
    out_w, out_h = out_w * scale, out_h * scale
    if min(out_w, out_h) < RASTER_MIN_SIDE:
        grow = RASTER_MIN_SIDE / min(out_w, out_h)
        out_w, out_h = out_w * grow, out_h * grow
    landscape = out_w >= out_h
    max_w = RASTER_MAX_LONG_SIDE if landscape else RASTER_MAX_SHORT_SIDE
    max_h = RASTER_MAX_SHORT_SIDE if landscape else RASTER_MAX_LONG_SIDE
    return (
        _even_within(out_w, RASTER_MIN_SIDE, max_w),
        _even_within(out_h, RASTER_MIN_SIDE, max_h),
    )


def build_output_plan(
    output_bucket: str,
    base_prefix: str,
    config: MediaConvertSubmitConfigV2,
    *,
    has_audio: bool = True,
    source_dimensions: tuple[int, int] | None = None,
) -> list[dict[str, Any]]:
    """Describe every ladder output with its destination and identity.

    The plan is the shared vocabulary between the submit leg (job
    settings, job_handle metadata) and the completion leg (per-output
    Representation registration): one entry per ``outputs[]`` item, in
    ladder order.

    Args:
        output_bucket: S3 bucket name for MediaConvert outputs.
        base_prefix: Key prefix for this node run's outputs (no bucket).
        config: Validated 2.0.0 configuration.
        has_audio: Whether the source has at least one audio stream. When
            False, ``audio_stem`` entries are marked
            ``skipped: "no_audio_stream"`` — they stay in the plan (index
            alignment with ``config.outputs`` is load-bearing) but no output
            group is built and no representation is registered for them.
        source_dimensions: ``(width, height)`` of the source video when known
            (from ``source-media-info``). Needed for ``resolution: source`` and
            for anchored crops; a reframed output that needs them and has
            none raises ``ValueError`` (a permanent error upstream).

    Returns:
        A list of dicts, each with ``index``, ``kind``, ``name``,
        ``name_modifier``, ``output_bucket``, ``output_prefix`` and the
        kind-specific encode parameters.
    """
    plan: list[dict[str, Any]] = []
    base = base_prefix.rstrip("/")

    for index, output in enumerate(config.outputs):
        name_modifier = resolve_name_modifier(output, index)
        logical_name = output.name or f"{output.kind}_{index}"
        subdir = f"outputs/{index:02d}_{logical_name}"
        entry: dict[str, Any] = {
            "index": index,
            "kind": output.kind,
            "name": logical_name,
            "name_modifier": name_modifier,
            "output_bucket": output_bucket,
            "output_prefix": f"{base}/{subdir}/",
        }
        if isinstance(output, ProxyVideoOutput):
            entry.update(
                {
                    "codec": output.codec,
                    "rate_control": output.rate_control,
                    "quality_level": output.quality_level,
                    "max_height": output.max_height,
                    "max_bitrate_kbps": output.max_bitrate_kbps,
                    "container": output.container,
                    "audio_codec": output.audio_codec,
                    "audio_bitrate_kbps": output.audio_bitrate_kbps,
                    "audio_channels": output.audio_channels,
                    "audio_sample_rate": output.audio_sample_rate,
                }
            )
            raster = bounded_raster(source_dimensions, height=output.max_height)
            if raster:
                entry["raster"] = list(raster)
        elif isinstance(output, ReframedVideoOutput):
            entry.update(_reframed_plan_fields(output, source_dimensions))
        elif isinstance(output, AudioStemOutput):
            entry.update(
                {
                    # Container is derived from the codec so the completion
                    # leg can compute the expected extension without
                    # re-reading the config.
                    "container": audio_stem_container(output.audio_codec),
                    "audio_codec": output.audio_codec,
                    "audio_bitrate_kbps": output.audio_bitrate_kbps,
                    "audio_channels": output.audio_channels,
                    "audio_sample_rate": output.audio_sample_rate,
                }
            )
            if not has_audio:
                # A stem cannot exist without audio. Skipping (not failing)
                # matches the pipeline-wide rule: video-only sources are
                # normal content — silent clips, screen recordings.
                entry["skipped"] = "no_audio_stream"
        else:
            entry.update(
                {
                    "format": output.format,
                    "interval_seconds": output.interval_seconds,
                    "width": output.width,
                }
            )
            raster = bounded_raster(source_dimensions, width=output.width)
            if raster:
                entry["raster"] = list(raster)
        plan.append(entry)

    return plan


def _reframed_plan_fields(
    output: ReframedVideoOutput,
    source_dimensions: tuple[int, int] | None,
) -> dict[str, Any]:
    """Plan fields for a ``reframed_video``: target size, framing and crop window."""
    src_w, src_h = source_dimensions or (None, None)
    framing = output.framing
    if output.resolution == "source" and not (src_w and src_h):
        msg = (
            f"output {output.name or output.aspect_ratio!r}: resolution 'source' needs the "
            "source dimensions. Run source-media-info before this node or pick 720/1080."
        )
        raise ValueError(msg)
    width, height = target_size(
        output.aspect_ratio, output.resolution, source_width=src_w, source_height=src_h
    )
    fields: dict[str, Any] = {
        "codec": output.codec,
        "rate_control": output.rate_control,
        "quality_level": output.quality_level,
        "max_bitrate_kbps": output.max_bitrate_kbps,
        "container": output.container,
        "audio_codec": output.audio_codec,
        "audio_bitrate_kbps": output.audio_bitrate_kbps,
        "audio_channels": output.audio_channels,
        "audio_sample_rate": output.audio_sample_rate,
        "aspect_ratio": output.aspect_ratio,
        "resolution": output.resolution,
        "width": width,
        "height": height,
        "framing": framing.model_dump(),
        "framing_label": framing_label(framing),
    }
    if framing.kind == "anchored_crop":
        if not (src_w and src_h):
            msg = (
                f"output {output.name or output.aspect_ratio!r}: anchored_crop needs the "
                "source dimensions. Run source-media-info before this node."
            )
            raise ValueError(msg)
        fields["crop"] = crop_rectangle(src_w, src_h, output.aspect_ratio, framing.anchor)
    elif framing.kind == "crop_plan":
        label = output.name or output.aspect_ratio
        drawn_on = (framing.source_width, framing.source_height)
        if framing.source_width is not None and src_w and src_h and drawn_on != (src_w, src_h):
            msg = (
                f"output {label!r}: the crop plan was drawn on a "
                f"{framing.source_width}x{framing.source_height} source, but this source "
                f"is {src_w}x{src_h}. Redraw the plan for this source."
            )
            raise ValueError(msg)
        if framing.is_multi_span and not (src_w and src_h):
            msg = (
                f"output {label!r}: a crop plan with several boxes needs the source "
                "dimensions to check every box. Run source-media-info before this node."
            )
            raise ValueError(msg)
        for index, box in enumerate(framing.boxes):
            if src_w and src_h and (box.x + box.width > src_w or box.y + box.height > src_h):
                msg = (
                    f"output {label!r}: crop_plan box {index + 1} (from {box.t_ms} ms) at "
                    f"({box.x},{box.y}) {box.width}x{box.height} lies outside the "
                    f"{src_w}x{src_h} source."
                )
                raise ValueError(msg)
        if framing.is_multi_span:
            # 2.6.0: the crop moves to each stitched input; the output only resizes.
            fields["stitched"] = True
            fields["span_count"] = len(framing.boxes)
        else:
            box = framing.boxes[0]
            fields["crop"] = {"X": box.x, "Y": box.y, "Width": box.width, "Height": box.height}
    return fields


def build_job_settings(
    source: ResolvedSource,
    output_plan: list[dict[str, Any]],
    config: MediaConvertSubmitConfigV2,
    ctx: Any,
    *,
    has_audio: bool = True,
    clip: dict[str, Any] | None = None,
    spans: list[dict[str, Any]] | None = None,
) -> dict:
    """Build a complete MediaConvert CreateJob API request dict.

    ``spans`` (2.6.0, from :func:`reframe.plan_spans`) renders a multi-box crop plan:
    the input's ``Crop`` is the first span and each later span is a cropped video
    overlay of the same file (see :func:`_build_span_input`).

    One OutputGroup is emitted per plan entry: ``proxy_video`` entries
    become MP4 file-group outputs; ``frame_sequence`` entries become
    RAW frame-capture outputs.

    Args:
        source: Resolved source video location with s3_uri.
        output_plan: Per-output destination plan from
            :func:`build_output_plan` (same order as ``config.outputs``).
        config: Validated 2.0.0 configuration.
        ctx: Node execution context providing tenant_id, pipeline_id,
            execution_id, instance_id, and correlation_id.

    Returns:
        A dict matching the AWS MediaConvert CreateJob API structure,
        ready to be passed to ``mediaconvert.create_job(**result)``.
    """
    output_groups: list[dict[str, Any]] = []
    for output, plan_entry in zip(config.outputs, output_plan, strict=True):
        if plan_entry.get("skipped"):
            continue  # e.g. audio_stem on a video-only source
        if isinstance(output, ProxyVideoOutput):
            output_groups.append(_build_proxy_output_group(output, plan_entry, has_audio=has_audio))
        elif isinstance(output, ReframedVideoOutput):
            output_groups.append(
                _build_reframed_output_group(output, plan_entry, has_audio=has_audio)
            )
        elif isinstance(output, AudioStemOutput):
            output_groups.append(_build_audio_stem_output_group(output, plan_entry))
        elif isinstance(output, FrameSequenceOutput):
            output_groups.append(_build_frame_capture_output_group(output, plan_entry))

    execution_role_arn = os.environ.get("MEDIACONVERT_EXECUTION_ROLE_ARN", "")

    request: dict[str, Any] = {
        "Settings": {
            "Inputs": (
                [_build_span_input(source, config, spans, has_audio=has_audio, clip=clip)]
                if spans
                else [_build_input(source, config, has_audio=has_audio, clip=clip)]
            ),
            "OutputGroups": output_groups,
        },
        "AccelerationSettings": {"Mode": config.effective_acceleration_mode},
        "StatusUpdateInterval": "SECONDS_60",
        "Role": execution_role_arn,
        "Tags": _build_pipeline_context(ctx),
        "UserMetadata": _build_pipeline_context(ctx),
    }
    # 2.4.0: a dedicated queue (its "maximum concurrent feeds" setting is what lets
    # Smart features run). Absent → the account's default queue, as before.
    queue_arn = os.environ.get("MEDIACONVERT_QUEUE_ARN", "")
    if queue_arn:
        request["Queue"] = queue_arn
    return request


def _build_proxy_output_group(
    output: ProxyVideoOutput,
    plan_entry: dict[str, Any],
    *,
    has_audio: bool = True,
) -> dict:
    """Build a FILE_GROUP output group for one proxy video rendition.

    ``AudioDescriptions`` is included only when the source has audio: an
    output that references audio on a video-only input fails the whole
    MediaConvert job, and a silent clip is normal content.
    """
    destination = f"s3://{plan_entry['output_bucket']}/{plan_entry['output_prefix']}"

    proxy_output: dict[str, Any] = {
        "NameModifier": plan_entry["name_modifier"],
        "ContainerSettings": {
            "Container": "MP4",
            # Faststart: relocate the moov atom to the front so the
            # progressive MP4 starts playing before it fully downloads.
            "Mp4Settings": {"MoovPlacement": "PROGRESSIVE_DOWNLOAD"},
        },
        "VideoDescription": {
            "CodecSettings": _build_video_codec_settings(output),
            "Height": output.max_height,
            "ScalingBehavior": "DEFAULT",
            "AntiAlias": "ENABLED",
            # Deinterlace interlaced sources before encoding progressive.
            # Safe for progressive input: Control=NORMAL passes
            # already-progressive frames through untouched.
            "VideoPreprocessors": _build_video_preprocessors(output),
        },
    }
    _apply_raster(proxy_output["VideoDescription"], plan_entry)
    if has_audio:
        proxy_output["AudioDescriptions"] = [_build_audio_description(output)]

    return {
        "Name": f"Proxy {plan_entry['name']}",
        "OutputGroupSettings": {
            "Type": "FILE_GROUP_SETTINGS",
            "FileGroupSettings": {
                "Destination": destination,
            },
        },
        "Outputs": [proxy_output],
    }


#: MediaConvert ``ScalingBehavior`` per framing kind. ``anchored_crop`` and
#: ``crop_plan`` cut with an explicit ``Crop`` rectangle whose shape already
#: matches the output, so DEFAULT scaling then only resizes.
_SCALING_BY_FRAMING = {
    "center_crop": "FILL",
    "letterbox": "FIT",
    "smart_crop": "SMART_CROP",
    "anchored_crop": "DEFAULT",
    "crop_plan": "DEFAULT",
}


def _build_reframed_output_group(
    output: ReframedVideoOutput,
    plan_entry: dict[str, Any],
    *,
    has_audio: bool = True,
) -> dict:
    """Build a FILE_GROUP output group for one reframed rendition (2.4.0).

    The output has a fixed ``Width``×``Height`` of the target ratio. How the
    source is fitted:

    * ``center_crop`` → ``ScalingBehavior: FILL`` (scale to cover, cut the
      overflow evenly on both sides);
    * ``letterbox`` → ``FIT`` (scale to fit, pad black);
    * ``smart_crop`` → ``SMART_CROP`` (Elemental Inference region of interest);
    * ``anchored_crop`` / one-box ``crop_plan`` → an explicit ``Crop`` rectangle
      of the target shape, then DEFAULT scaling to the output size.
    """
    destination = f"s3://{plan_entry['output_bucket']}/{plan_entry['output_prefix']}"
    framing_kind = plan_entry["framing"]["kind"]

    video_description: dict[str, Any] = {
        "CodecSettings": _build_video_codec_settings(output),
        "Width": plan_entry["width"],
        "Height": plan_entry["height"],
        "ScalingBehavior": _SCALING_BY_FRAMING[framing_kind],
        "AntiAlias": "ENABLED",
        "VideoPreprocessors": _build_video_preprocessors(output),
    }
    if plan_entry.get("crop"):
        video_description["Crop"] = dict(plan_entry["crop"])

    reframed_output: dict[str, Any] = {
        "NameModifier": plan_entry["name_modifier"],
        "ContainerSettings": {
            "Container": "MP4",
            "Mp4Settings": {"MoovPlacement": "PROGRESSIVE_DOWNLOAD"},
        },
        "VideoDescription": video_description,
    }
    if has_audio:
        reframed_output["AudioDescriptions"] = [_build_audio_description(output)]

    return {
        "Name": f"Reframe {plan_entry['name']}",
        "OutputGroupSettings": {
            "Type": "FILE_GROUP_SETTINGS",
            "FileGroupSettings": {"Destination": destination},
        },
        "Outputs": [reframed_output],
    }


def _build_audio_stem_output_group(
    output: AudioStemOutput,
    plan_entry: dict[str, Any],
) -> dict:
    """Build a FILE_GROUP output group for one audio-only stem output.

    The output deliberately carries **no VideoDescription** — audio-only.
    NOTE (verified live): MediaConvert still conforms every output of the
    job to the job's video timeline when the input has a video track, so
    this does NOT preserve audio that outlives the video; see the
    AudioStemOutput caveat in config_model.py.
    """
    destination = f"s3://{plan_entry['output_bucket']}/{plan_entry['output_prefix']}"
    container = audio_stem_container(output.audio_codec)

    container_settings: dict[str, Any] = {"Container": container}
    if container == "MP4":
        # Faststart, same as the proxy: consumers (players, transcription
        # services) can start reading before the object fully downloads.
        container_settings["Mp4Settings"] = {"MoovPlacement": "PROGRESSIVE_DOWNLOAD"}

    return {
        "Name": f"Audio Stem {plan_entry['name']}",
        "OutputGroupSettings": {
            "Type": "FILE_GROUP_SETTINGS",
            "FileGroupSettings": {
                "Destination": destination,
            },
        },
        "Outputs": [
            {
                "NameModifier": plan_entry["name_modifier"],
                "ContainerSettings": container_settings,
                "AudioDescriptions": [_build_audio_description(output)],
            }
        ],
    }


def _build_video_codec_settings(output: ProxyVideoOutput | ReframedVideoOutput) -> dict:
    """Build H.264 / H.265 codec settings for a proxy rendition.

    ``InterlaceMode: PROGRESSIVE`` tells the ENCODER to emit progressive
    frames; it does not deinterlace interlaced source content. The actual
    field-combing removal is a preprocessor —
    :func:`_build_video_preprocessors`.

    H.264 uses ``CodecProfile: HIGH``. High is universally supported by
    every browser, device and NLE that decodes H.264 at all (Baseline/Main
    are the constrained profiles for very old hardware), and is roughly
    10% more bit-efficient than Main at the same quality — 8-bit 4:2:0
    High needs no AVC-I license and stays in MediaConvert's basic tier.
    """
    settings: dict[str, Any] = {
        "InterlaceMode": "PROGRESSIVE",
        "RateControlMode": output.rate_control,
        "MaxBitrate": output.max_bitrate_kbps * 1000,
        "SceneChangeDetect": "ENABLED",
        "FramerateControl": "INITIALIZE_FROM_SOURCE",
    }
    if output.rate_control == "QVBR":
        settings["QvbrSettings"] = {"QvbrQualityLevel": output.quality_level}

    if output.codec == "H265":
        settings["CodecProfile"] = "MAIN_MAIN"
        return {"Codec": "H_265", "H265Settings": settings}

    settings["CodecProfile"] = "HIGH"
    return {"Codec": "H_264", "H264Settings": settings}


def _build_video_preprocessors(_output: ProxyVideoOutput | ReframedVideoOutput) -> dict[str, Any]:
    """Build the ``VideoPreprocessors`` block for a proxy rendition.

    Deinterlacing is the one preprocessor a viewing proxy always wants and
    2.0.0/2.1.0 omitted entirely: the encoder was told to emit progressive
    frames (``InterlaceMode: PROGRESSIVE``) but nothing removed the field
    combing first, so an interlaced source — MXF/XDCAM/HDV/DV, i.e. exactly
    the tape-era material MXF input support exists for — produced a proxy
    with visible comb artifacts on every motion edge. The v1 pipeline
    always deinterlaced (``video_proxy_thumbnail_post_request.jinja``);
    that behavior is restored here.

    ``Control: NORMAL`` (the MediaConvert default) makes this safe to send
    unconditionally: frames already tagged progressive are passed through
    untouched, and only frames tagged otherwise are converted. Progressive
    sources — the overwhelming majority — are therefore unaffected.
    ``FORCE_ALL_FRAMES`` would reprocess genuinely-progressive frames and
    lower quality, so it is deliberately not used.

    ``Algorithm: INTERPOLATE`` is motion-adaptive interpolation, which
    produces sharper pictures than ``BLEND``; sharpness is what matters for
    a frame-accurate review proxy.
    """
    return {
        "Deinterlacer": {
            "Algorithm": "INTERPOLATE",
            "Mode": "DEINTERLACE",
            "Control": "NORMAL",
        }
    }


def _build_audio_description(
    output: ProxyVideoOutput | AudioStemOutput | ReframedVideoOutput,
) -> dict:
    """Build the audio description for a proxy rendition or audio stem."""
    codec_settings: dict[str, Any]

    if output.audio_codec == "AAC":
        codec_settings = {
            "Codec": "AAC",
            "AacSettings": {
                "Bitrate": output.audio_bitrate_kbps * 1000,
                "CodingMode": _audio_channels_to_coding_mode(output.audio_channels),
                "SampleRate": output.audio_sample_rate,
                "RateControlMode": "CBR",
            },
        }
    elif output.audio_codec == "MP3":
        codec_settings = {
            "Codec": "MP3",
            "Mp3Settings": {
                "Bitrate": output.audio_bitrate_kbps * 1000,
                "Channels": output.audio_channels,
                "SampleRate": output.audio_sample_rate,
                "RateControlMode": "CBR",
            },
        }
    else:  # OPUS
        codec_settings = {
            "Codec": "OPUS",
            "OpusSettings": {
                "Bitrate": output.audio_bitrate_kbps * 1000,
                "Channels": output.audio_channels,
                "SampleRate": output.audio_sample_rate,
            },
        }

    return {"CodecSettings": codec_settings}


def _audio_channels_to_coding_mode(channels: int) -> str:
    """Convert channel count to AAC coding mode string."""
    if channels == 1:
        return "CODING_MODE_1_0"
    if channels == 6:
        return "CODING_MODE_5_1"
    return "CODING_MODE_2_0"


def _build_frame_capture_output_group(
    output: FrameSequenceOutput,
    plan_entry: dict[str, Any],
) -> dict:
    """Build a FILE_GROUP output group for one frame-capture output.

    Frame captures are deinterlaced for the same reason the proxy is: an
    interlaced source otherwise yields comb-artifacted JPEGs, and those
    frames become the scrub filmstrip AND the poster thumbnail — the two
    most-viewed images of the asset. ``Control: NORMAL`` keeps progressive
    sources untouched.
    """
    destination = f"s3://{plan_entry['output_bucket']}/{plan_entry['output_prefix']}"

    frame_capture_settings: dict[str, Any] = {
        # 1 frame every N seconds.
        "FramerateNumerator": 1,
        "FramerateDenominator": output.interval_seconds,
    }
    if output.format == "JPEG":
        frame_capture_settings["Quality"] = 80
    # PNG has no quality setting.

    video_description: dict[str, Any] = {
        "CodecSettings": {
            "Codec": "FRAME_CAPTURE",
            "FrameCaptureSettings": frame_capture_settings,
        },
        "Width": output.width,
        "ScalingBehavior": "DEFAULT",
        "VideoPreprocessors": {
            "Deinterlacer": {
                "Algorithm": "INTERPOLATE",
                "Mode": "DEINTERLACE",
                "Control": "NORMAL",
            }
        },
    }
    _apply_raster(video_description, plan_entry)

    return {
        "Name": f"Frames {plan_entry['name']}",
        "OutputGroupSettings": {
            "Type": "FILE_GROUP_SETTINGS",
            "FileGroupSettings": {
                "Destination": destination,
            },
        },
        "Outputs": [
            {
                "NameModifier": plan_entry["name_modifier"],
                "VideoDescription": video_description,
                "ContainerSettings": {
                    "Container": "RAW",
                },
            }
        ],
    }


def _apply_raster(video_description: dict[str, Any], plan_entry: dict[str, Any]) -> None:
    """Fix both sides when the plan bounded the raster (see :func:`bounded_raster`)."""
    raster = plan_entry.get("raster")
    if raster:
        video_description["Width"], video_description["Height"] = raster


def _build_input(
    source: ResolvedSource,
    config: MediaConvertSubmitConfigV2,
    *,
    has_audio: bool = True,
    clip: dict[str, Any] | None = None,
) -> dict:
    """Build the input block for the MediaConvert job.

    ``input.pad_video`` maps to ``VideoSelector.PadVideo = BLACK``:
    MediaConvert synthesizes black frames so the video track (and with it
    the job timeline every output is conformed to) matches the audio
    duration — a source whose audio outlives its video keeps its complete
    program in every output instead of being truncated at the video end.

    Both the audio selector and ``PadVideo`` are dropped for a video-only
    source: MediaConvert rejects ``PadVideo`` without a matching audio
    selector ("You set Pad video to Black (BLACK), but did not specify an
    Audio selector with audio"), and padding-to-audio-duration is
    meaningless with no audio to pad to.
    """
    video_selector: dict[str, Any] = {}
    if config.input.pad_video and has_audio:
        video_selector["PadVideo"] = "BLACK"
    input_block: dict[str, Any] = {
        "FileInput": source.s3_uri,
        "VideoSelector": video_selector,
        "TimecodeSource": "ZEROBASED",
    }
    if clip:
        # ZEROBASED timecode: the clip is addressed from the start of the file.
        input_block["InputClippings"] = [
            {"StartTimecode": clip["start_timecode"], "EndTimecode": clip["end_timecode"]}
        ]
    if has_audio:
        input_block["AudioSelectors"] = {
            "Audio Selector 1": {
                "DefaultSelection": "DEFAULT",
            },
        }
    return input_block


def _build_span_input(
    source: ResolvedSource,
    config: MediaConvertSubmitConfigV2,
    spans: list[dict[str, Any]],
    *,
    has_audio: bool,
    clip: dict[str, Any] | None,
) -> dict:
    """ONE input that renders every crop-plan span (2.6.0).

    The first span is the input's own ``Crop``. Every later span is a video overlay of
    the same file, clipped to that span, cropped to its box and scaled over the whole
    frame. Audio comes only from the base input, so it plays uninterrupted.

    Why not one input per span: MediaConvert concatenates inputs with a ~12-16 ms audio
    dropout at every join (measured in a test deployment, which is audible in speech.
    Overlays keep the audio bit-identical to an uncut render and are frame-exact.

    Overlay times are the base input's ZEROBASED source timecode, so a segment clip on
    the base input needs no offset. ``EndTimecode`` is inclusive: span ``[start, end)``
    ends on frame ``end - 1``; an open last span runs to the end of the file.
    """
    frame_rate = spans[0]["frame_rate"]
    block = _build_input(source, config, has_audio=has_audio, clip=clip)
    first = spans[0]["crop"]
    block["Crop"] = dict(first)
    overlays: list[dict[str, Any]] = []
    for span in spans[1:]:
        start = frame_timecode(span["start_frame"], frame_rate)
        end = (
            frame_timecode(span["end_frame"] - 1, frame_rate)
            if span["end_frame"] is not None
            else None
        )
        clipping: dict[str, str] = {"StartTimecode": start}
        if end:
            clipping["EndTimecode"] = end
        crop = span["crop"]
        overlay: dict[str, Any] = {
            "Input": {
                "FileInput": source.s3_uri,
                "TimecodeSource": "ZEROBASED",
                "InputClippings": [clipping],
            },
            "Crop": {
                "X": crop["X"],
                "Y": crop["Y"],
                "Width": crop["Width"],
                "Height": crop["Height"],
                "Unit": "PIXELS",
            },
            # Positions are in the base input's (already cropped) frame: cover all of it.
            "InitialPosition": {
                "XPosition": 0,
                "YPosition": 0,
                "Width": first["Width"],
                "Height": first["Height"],
                "Unit": "PIXELS",
            },
            "StartTimecode": start,
            "Playback": "ONCE",
        }
        if end:
            overlay["EndTimecode"] = end
        overlays.append(overlay)
    if overlays:
        block["VideoOverlays"] = overlays
    return block


def frame_timecode(frame_index: int, frame_rate: float) -> str:
    """A ZEROBASED ``HH:MM:SS:FF`` label for a frame index (nominal integer base)."""
    rate = Fraction(str(frame_rate))
    nominal = max(1, -(-rate.numerator // rate.denominator))
    seconds, frames = divmod(frame_index, nominal)
    minutes, secs = divmod(seconds, 60)
    hours, mins = divmod(minutes, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}:{frames:02d}"


def _build_pipeline_context(ctx: Any) -> dict[str, str]:
    """Pipeline context for MediaConvert Tags and UserMetadata.

    UserMetadata is echoed on MediaConvert completion events, enabling
    the AsyncJobCompletionRouter to correlate events back to the correct
    pipeline execution without additional lookups.
    """
    return {
        "tenant_id": getattr(ctx, "tenant_id", ""),
        "pipeline_id": getattr(ctx, "pipeline_id", ""),
        "execution_id": getattr(ctx, "execution_id", ""),
        "instance_id": getattr(ctx, "instance_id", ""),
        "correlation_id": getattr(ctx, "correlation_id", ""),
    }


def clip_timecodes(start_ms: int, end_ms: int, frame_rate: float) -> dict[str, Any]:
    """A half-open segment window as ZEROBASED ``HH:MM:SS:FF`` timecodes (2.3.0).

    MediaConvert's ``EndTimecode`` is inclusive. The first included frame is
    ``floor(start * actual_rate)`` and the last is ``ceil(end * actual_rate) - 1``:
    this covers the whole ``[start, end)`` window without including the frame at an
    exact end boundary. Timecode labels use the nominal integer frame base, but frame
    indices are calculated at the actual rate; otherwise 29.97 footage drifts about
    3.6 seconds per hour when treated as 30 fps.
    """
    if end_ms <= start_ms:
        msg = f"clip window must end after it starts: {start_ms}–{end_ms} ms"
        raise ValueError(msg)
    rate = Fraction(str(frame_rate))
    if rate <= 0:
        raise ValueError(f"clip frame rate must be positive, got {frame_rate!r}")
    nominal = max(1, -(-rate.numerator // rate.denominator))

    def _tc(total_frames: int) -> str:
        seconds, frames = divmod(total_frames, nominal)
        minutes, secs = divmod(seconds, 60)
        hours, mins = divmod(minutes, 60)
        return f"{hours:02d}:{mins:02d}:{secs:02d}:{frames:02d}"

    scale = 1000 * rate.denominator
    start_frames = (start_ms * rate.numerator) // scale
    end_exclusive = -((-end_ms * rate.numerator) // scale)
    end_frame = max(start_frames, end_exclusive - 1)
    return {
        "start_ms": start_ms,
        "end_ms": end_ms,
        "frame_rate": frame_rate,
        "start_timecode": _tc(start_frames),
        "end_timecode": _tc(end_frame),
    }
