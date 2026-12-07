"""Main handler for the mediaconvert-proxy-finalize pipeline node.

Validates MediaConvert transcoding outputs, extracts technical metadata,
generates frame manifests, and **emits the transcode output location +
technical metadata** for the downstream ``s3-copy`` and
``representation-register`` (derive) nodes.

This node no longer copies the proxy to the managed Derived bucket or registers
a ``viewing_proxy`` representation itself — in the always-transcode Default
Video Pipeline that work moved downstream so the proxy becomes a managed-origin
representation produced by an explicit copy + register step.

Requirements validated:

* **10.1** — Validates proxy MP4 file exists at expected S3 path.
* **10.2** — Validates frame files exist at expected S3 prefix.
* **10.3** — Extracts technical metadata (duration, resolution, codec, bitrate).
* **10.4** — Generates frame manifest JSON with all frame paths and timestamps.
* **13.5** — Emits ProxyTranscodeCompleted domain event.

Output contract: ``{output_location: {uri, bucket, key}, technical, frame_manifest}``
where ``output_location`` points at the transcode output in the connector/data
bucket (the transient working area). The downstream ``s3-copy`` node copies that
to the Derived bucket and ``representation-register`` registers it
``origin="managed"``.

1.1.0: understands BOTH producer job-handle shapes —

* ``mediaconvert-submit`` **1.x**: flat ``output_paths`` (``proxy_key`` /
  ``proxy_prefix`` / ``frame_prefix``) forwarded by the async job router.
* ``mediaconvert-submit`` **2.x**: ``job_handle.metadata.output_plan`` (one
  entry per ladder output). The proxy is located by matching the terminal
  event's actual output paths against the ``proxy_video`` entry's destination
  prefix (falling back to the MediaConvert naming convention), and the frame
  prefix / interval / format / width come from the ``frame_sequence`` entry.

1.2.1: a 2.x plan with **no** ``proxy_video`` entry is a legitimate
frames-only job — padded proxies (``input.pad_video``) must run in a separate
MediaConvert job because ``PadVideo`` requires every output group to carry an
audio output, which a frame-capture group cannot. For such plans the proxy
steps are skipped, ``output_location`` is ``None``, ``technical`` is empty,
and no ``ProxyTranscodeCompleted`` event is published.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone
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

from node_middleware import node_handler, NodeContext, NodeInput, NodeOutput  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event names
JOURNAL_PROXY_VALIDATED = "PROXY_FINALIZE_PROXY_VALIDATED"
JOURNAL_FRAMES_VALIDATED = "PROXY_FINALIZE_FRAMES_VALIDATED"
JOURNAL_METADATA_EXTRACTED = "PROXY_FINALIZE_METADATA_EXTRACTED"
JOURNAL_MANIFEST_GENERATED = "PROXY_FINALIZE_MANIFEST_GENERATED"
JOURNAL_COMPLETED = "PROXY_FINALIZE_COMPLETED"


class ProxyValidationError(Exception):
    """Raised when proxy.mp4 does not exist at the expected S3 path."""

    pass


class FrameValidationError(Exception):
    """Raised when frame files are missing at the expected S3 prefix."""

    pass


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Validate outputs and emit the transcode output location + technical.

    Flow:
        1. Read completion result from upstream
        2. Validate proxy.mp4 exists at expected S3 path
        3. Validate frame files exist at expected S3 prefix
        4. Extract technical metadata
        5. Generate frame manifest JSON
        6. Build the transcode output location (connector/data bucket)
        7. Emit ProxyTranscodeCompleted domain event
        8. Return {output_location, technical, frame_manifest} as NodeOutput

    The copy to the managed Derived bucket and the ``viewing_proxy``
    registration are handled by the downstream ``s3-copy`` and
    ``representation-register`` (derive) nodes.

    Args:
        ctx: Node execution context with pipeline identity and helpers.
        inputs: Node input payload from upstream wait-for-async-job node.

    Returns:
        NodeOutput containing the transcode output location, technical
        metadata, and the frame manifest.
    """
    log = ctx.logger if ctx.logger else logger

    # 1. Read completion result from upstream
    completion = inputs.data
    job_handle = completion.get("job_handle", {})
    terminal_status = completion.get("terminal_status", "COMPLETE")
    terminal_event_ref = completion.get("terminal_event_ref", "")
    output_paths = completion.get("output_paths", {})
    completed_at = completion.get(
        "completed_at", datetime.now(timezone.utc).isoformat()
    )

    # Extract config
    config = ctx.config
    metadata_from_handle = job_handle.get("metadata", {})
    output_plan = metadata_from_handle.get("output_plan") or []

    if output_plan:
        # mediaconvert-submit 2.x: per-output plan captured at submit time.
        layout = resolve_layout_from_output_plan(
            ctx, output_plan, output_paths, metadata_from_handle, terminal_event_ref
        )
    else:
        # mediaconvert-submit 1.x: flat output_paths forwarded by the router.
        layout = resolve_layout_from_output_paths(ctx, output_paths)

    data_bucket = layout["data_bucket"]
    proxy_key = layout["proxy_key"]
    frame_prefix = layout["frame_prefix"]
    plan_proxy_entry = layout.get("plan_proxy_entry")
    plan_stem_entry = layout.get("plan_stem_entry")
    stem_key = layout.get("stem_key", "")
    frame_interval_seconds = layout.get("frame_interval_seconds") or config.get(
        "frame_interval_seconds", 1
    )
    proxy_s3_uri = f"s3://{data_bucket}/{proxy_key}" if proxy_key else ""
    stem_s3_uri = f"s3://{data_bucket}/{stem_key}" if stem_key else ""

    log.info(
        "Starting proxy finalize",
        extra={
            "terminal_status": terminal_status,
            "proxy_key": proxy_key,
            "frame_prefix": frame_prefix,
            "producer_shape": "output_plan" if output_plan else "output_paths",
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1.2.1: a 2.x output_plan WITHOUT a proxy_video entry is a legitimate
    # frames-only job (padded proxies must run in a separate MediaConvert job
    # because PadVideo requires every output group to carry an audio output,
    # which a frame-capture group cannot). For such jobs every proxy-specific
    # step is skipped and ``output_location`` is emitted as None. 1.x flat
    # handles keep requiring a proxy (unchanged behavior).
    proxy_expected = bool(plan_proxy_entry) if output_plan else True

    # 2. Validate proxy.mp4 exists at expected S3 path (HeadObject)
    proxy_metadata: dict = {}
    if proxy_expected:
        proxy_metadata = validate_proxy_exists(ctx, data_bucket, proxy_key)
        log.info(
            JOURNAL_PROXY_VALIDATED,
            extra={
                "journal_event": JOURNAL_PROXY_VALIDATED,
                "proxy_s3_uri": proxy_s3_uri,
                "content_length": proxy_metadata.get("content_length", 0),
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    # 3. Validate frame files exist at expected S3 prefix (ListObjectsV2)
    frame_files = validate_frames_exist(ctx, data_bucket, frame_prefix)
    log.info(
        JOURNAL_FRAMES_VALIDATED,
        extra={
            "journal_event": JOURNAL_FRAMES_VALIDATED,
            "frame_count": len(frame_files),
            "frame_prefix": frame_prefix,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 4. Extract technical metadata (proxy-derived — empty for frames-only jobs)
    technical_metadata: dict = {}
    if proxy_expected:
        technical_metadata = extract_technical_metadata(
            ctx,
            proxy_metadata,
            job_handle,
            terminal_event_ref,
            plan_proxy_entry,
            proxy_s3_uri=proxy_s3_uri,
        )
        log.info(
            JOURNAL_METADATA_EXTRACTED,
            extra={
                "journal_event": JOURNAL_METADATA_EXTRACTED,
                "metadata": technical_metadata,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    # 5. Generate frame manifest JSON
    source_asset_id = job_handle.get("metadata", {}).get("source_asset_id", "")
    frame_manifest = generate_frame_manifest(
        frame_files=frame_files,
        data_bucket=data_bucket,
        frame_prefix=frame_prefix,
        source_asset_id=source_asset_id,
        interval_seconds=frame_interval_seconds,
        frame_format=layout.get("frame_format")
        or metadata_from_handle.get("frame_format", "JPEG"),
        frame_width=layout.get("frame_width")
        or metadata_from_handle.get("frame_width", 320),
    )
    log.info(
        JOURNAL_MANIFEST_GENERATED,
        extra={
            "journal_event": JOURNAL_MANIFEST_GENERATED,
            "total_frames": frame_manifest["total_frames"],
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 6. Emit the transcode output location (in the connector/data bucket) for
    # the downstream copy + register nodes. The proxy → Derived copy and the
    # managed ``viewing_proxy`` registration now live in the ``s3-copy`` and
    # ``representation-register`` (derive) nodes respectively — this node only
    # validates the job, probes technical metadata, and hands off the output
    # location.
    output_location = (
        {
            "uri": proxy_s3_uri,
            "bucket": data_bucket,
            "key": proxy_key,
        }
        if proxy_expected
        else None
    )

    # 6b. Audio stem (mediaconvert-submit 2.1.0 audio_stem output): validate it
    # exists and emit its location + technical for a downstream copy + register
    # chain. NOTE: like every MediaConvert output, the stem is conformed to the
    # job's video timeline (verified live) — it is NOT guaranteed to carry
    # audio that outlives the video track. Absent from the plan → both fields
    # are None and old pipelines are untouched.
    audio_stem_location = None
    audio_technical = None
    if plan_stem_entry and stem_key:
        stem_metadata = validate_stem_exists(ctx, data_bucket, stem_key)
        container = plan_stem_entry.get("container", "MP4")
        audio_stem_location = {
            "uri": stem_s3_uri,
            "bucket": data_bucket,
            "key": stem_key,
        }
        audio_technical = {
            "mediaType": "audio",
            "codec": plan_stem_entry.get("audio_codec", "AAC"),
            "audio_bitrate_kbps": plan_stem_entry.get("audio_bitrate_kbps", 0),
            "audio_channels": plan_stem_entry.get("audio_channels", 0),
            "audio_sample_rate": plan_stem_entry.get("audio_sample_rate", 0),
            "container": container,
            "content_type": "audio/mp4" if container == "MP4" else "audio/mpeg",
            "file_size_bytes": stem_metadata.get("content_length", 0),
        }
        stem_duration = _stem_duration_seconds(
            ctx, terminal_event_ref, stem_s3_uri
        )
        if stem_duration:
            audio_technical["duration_seconds"] = stem_duration
        log.info(
            "PROXY_FINALIZE_AUDIO_STEM_VALIDATED",
            extra={
                "journal_event": "PROXY_FINALIZE_AUDIO_STEM_VALIDATED",
                "stem_s3_uri": stem_s3_uri,
                "content_length": stem_metadata.get("content_length", 0),
                "duration_seconds": stem_duration,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )

    # 8. Emit ProxyTranscodeCompleted domain event
    # ProxyTranscodeCompleted describes a produced proxy — frames-only jobs
    # produce none, so no event.
    if ctx.events and proxy_expected:
        ctx.events.publish(
            detail_type="ProxyTranscodeCompleted",
            detail={
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
                "source_asset_id": source_asset_id,
                "proxy_s3_uri": proxy_s3_uri,
                "frame_count": len(frame_files),
                "technical_metadata": technical_metadata,
                "completed_at": completed_at,
            },
        )

    log.info(
        JOURNAL_COMPLETED,
        extra={
            "journal_event": JOURNAL_COMPLETED,
            "proxy_s3_uri": proxy_s3_uri,
            "frame_count": len(frame_files),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 9. Return the transcode output location + technical metadata as NodeOutput.
    # ``source_asset_id`` is forwarded at the top level so the immediately
    # downstream ``s3-copy`` node can reference it (a node only receives its
    # single immediate predecessor's output, and the source-media-info node is
    # no longer adjacent in the linear graph).
    return NodeOutput(
        data={
            "output_location": output_location,
            "technical": technical_metadata,
            "frame_manifest": frame_manifest,
            "source_asset_id": source_asset_id,
            # 1.2.0: audio stem (None when the job produced none).
            "audio_stem_location": audio_stem_location,
            "audio_technical": audio_technical,
        }
    )


def resolve_layout_from_output_paths(
    ctx: NodeContext, output_paths: dict
) -> dict[str, Any]:
    """Resolve the output layout from a 1.x flat ``output_paths`` dict.

    MediaConvert writes the proxy to the node's normal output bucket
    (pipeline-data); the producer may forward the exact bucket in
    output_paths, else fall back to ctx.data_bucket. Prefer the producer's
    actual output key (the async router forwards the exact
    ``outputFilePaths`` from the terminal event) — MediaConvert names the
    file after the input, not ``proxy.mp4``. Fall back to the prefix
    convention only when the explicit key is absent.
    """
    proxy_prefix = output_paths.get("proxy_prefix", "")
    data_bucket = output_paths.get("output_bucket") or ctx.data_bucket
    proxy_key = output_paths.get("proxy_key") or (
        f"{proxy_prefix}/proxy.mp4" if proxy_prefix else ""
    )
    return {
        "data_bucket": data_bucket,
        "proxy_key": proxy_key,
        "frame_prefix": output_paths.get("frame_prefix", ""),
    }


def resolve_layout_from_output_plan(
    ctx: NodeContext,
    output_plan: list[dict[str, Any]],
    output_paths: dict,
    handle_metadata: dict,
    terminal_event_ref: str,
) -> dict[str, Any]:
    """Resolve the output layout from a 2.x ``output_plan`` job handle.

    The plan carries one entry per ladder output with its destination
    ``output_bucket`` / ``output_prefix``. The proxy is the first
    ``proxy_video`` entry; its actual key is located by matching S3 URIs
    (the router's primary path, then the terminal event's
    ``outputFilePaths``) against the entry's destination prefix, falling
    back to MediaConvert's ``{input_basename}{NameModifier}.mp4`` naming
    convention. Frame settings come from the first ``frame_sequence`` entry.
    """
    proxy_entry = next((e for e in output_plan if e.get("kind") == "proxy_video"), None)
    frame_entry = next(
        (e for e in output_plan if e.get("kind") == "frame_sequence"), None
    )
    stem_entry = next((e for e in output_plan if e.get("kind") == "audio_stem"), None)

    data_bucket = (
        (proxy_entry or frame_entry or stem_entry or {}).get("output_bucket")
        or output_paths.get("output_bucket")
        or ctx.data_bucket
    )

    # Every actual output path from the terminal event, shared by the proxy
    # and audio-stem key resolution below.
    event_paths = _terminal_event_output_paths(ctx, terminal_event_ref)

    proxy_key = ""
    if proxy_entry:
        bucket = proxy_entry.get("output_bucket") or data_bucket
        wanted_prefix = f"s3://{bucket}/{proxy_entry.get('output_prefix', '')}"

        # 1. The router's primary output path, when it lives under the proxy
        #    entry's destination (with multiple output groups the router's
        #    "first path" may belong to the frame group instead).
        candidates = [output_paths.get("proxy_uri") or ""]
        # 2. Every actual output path from the terminal event.
        candidates.extend(event_paths)
        for path in candidates:
            if path.startswith(wanted_prefix) and path.endswith(".mp4"):
                proxy_key = path[len(f"s3://{bucket}/") :]
                break

        # 3. Convention fallback: MediaConvert names the output after the
        #    input basename plus the entry's name modifier.
        if not proxy_key:
            basename = handle_metadata.get("source_basename", "")
            proxy_key = (
                f"{proxy_entry.get('output_prefix', '')}"
                f"{basename}{proxy_entry.get('name_modifier', '')}.mp4"
            )

    # Audio stem (mediaconvert-submit 2.1.0): resolved by the same
    # match-by-destination-prefix approach; the extension follows the plan
    # entry's container (AAC→MP4→.mp4, MP3→RAW→.mp3).
    stem_key = ""
    if stem_entry:
        bucket = stem_entry.get("output_bucket") or data_bucket
        wanted_prefix = f"s3://{bucket}/{stem_entry.get('output_prefix', '')}"
        extension = ".mp4" if stem_entry.get("container", "MP4") == "MP4" else ".mp3"
        for path in event_paths:
            if path.startswith(wanted_prefix) and path.endswith(extension):
                stem_key = path[len(f"s3://{bucket}/") :]
                break
        if not stem_key:
            basename = handle_metadata.get("source_basename", "")
            stem_key = (
                f"{stem_entry.get('output_prefix', '')}"
                f"{basename}{stem_entry.get('name_modifier', '')}{extension}"
            )

    layout: dict[str, Any] = {
        "data_bucket": data_bucket,
        "proxy_key": proxy_key,
        "frame_prefix": frame_entry.get("output_prefix", "") if frame_entry else "",
        "plan_proxy_entry": proxy_entry,
        "plan_stem_entry": stem_entry,
        "stem_key": stem_key,
    }
    if frame_entry:
        layout["frame_interval_seconds"] = frame_entry.get("interval_seconds")
        layout["frame_format"] = frame_entry.get("format")
        layout["frame_width"] = frame_entry.get("width")
    return layout


def _terminal_event_output_paths(
    ctx: NodeContext, terminal_event_ref: str
) -> list[str]:
    """All ``s3://`` output file paths from the terminal event, if readable."""
    if not terminal_event_ref or not ctx.s3:
        return []
    terminal_event = _read_terminal_event(ctx, terminal_event_ref)
    if not terminal_event:
        return []
    paths: list[str] = []
    detail = terminal_event.get("detail", {})
    for group in detail.get("outputGroupDetails", []) or []:
        for output in group.get("outputDetails", []) or []:
            for path in output.get("outputFilePaths", []) or []:
                if isinstance(path, str) and path.startswith("s3://"):
                    paths.append(path)
    return paths


def validate_proxy_exists(ctx: NodeContext, bucket: str, key: str) -> dict:
    """Validate that proxy.mp4 exists at the expected S3 path using HeadObject.

    Args:
        ctx: Node context with S3 helpers.
        bucket: S3 bucket name.
        key: S3 object key for proxy.mp4.

    Returns:
        Dict with content_length, content_type, and last_modified from HeadObject.

    Raises:
        ProxyValidationError: If the proxy file does not exist.
    """
    if not key:
        raise ProxyValidationError("No proxy key provided in output_paths")

    try:
        response = ctx.s3.client.head_object(Bucket=bucket, Key=key)
        return {
            "content_length": response.get("ContentLength", 0),
            "content_type": response.get("ContentType", "video/mp4"),
            "last_modified": response.get("LastModified", ""),
        }
    except Exception as e:
        raise ProxyValidationError(
            f"Proxy file not found at s3://{bucket}/{key}: {e}"
        ) from e


def validate_stem_exists(ctx: NodeContext, bucket: str, key: str) -> dict:
    """Validate that the audio stem exists at the expected S3 path.

    Same HeadObject contract as :func:`validate_proxy_exists` — when the
    output plan promised a stem, its absence is a hard failure (COMPLETE
    status with a missing output means something upstream is wrong).
    """
    try:
        response = ctx.s3.client.head_object(Bucket=bucket, Key=key)
        return {
            "content_length": response.get("ContentLength", 0),
            "content_type": response.get("ContentType", "audio/mp4"),
            "last_modified": response.get("LastModified", ""),
        }
    except Exception as e:
        raise ProxyValidationError(
            f"Audio stem not found at s3://{bucket}/{key}: {e}"
        ) from e


def _stem_duration_seconds(
    ctx: NodeContext, terminal_event_ref: str, stem_s3_uri: str
) -> float | None:
    """The stem's duration from the terminal event, when reported.

    MediaConvert reports ``durationInMs`` per output; the stem's output is
    matched by its file path so the proxy's (video-conformed, possibly
    shorter) duration can never be mistaken for the stem's.
    """
    if not terminal_event_ref or not ctx.s3 or not stem_s3_uri:
        return None
    terminal_event = _read_terminal_event(ctx, terminal_event_ref)
    if not terminal_event:
        return None
    detail = terminal_event.get("detail", {})
    for group in detail.get("outputGroupDetails", []) or []:
        for output in group.get("outputDetails", []) or []:
            if stem_s3_uri in (output.get("outputFilePaths") or []):
                duration_ms = output.get("durationInMs")
                if duration_ms and duration_ms > 0:
                    return duration_ms / 1000.0
    return None


def validate_frames_exist(
    ctx: NodeContext, bucket: str, prefix: str
) -> list[dict[str, Any]]:
    """Validate that frame files exist at the expected S3 prefix using ListObjectsV2.

    Args:
        ctx: Node context with S3 helpers.
        bucket: S3 bucket name.
        prefix: S3 prefix where frame files are expected.

    Returns:
        List of dicts with key, size_bytes for each frame file found.

    Raises:
        FrameValidationError: If no frame files are found.
    """
    if not prefix:
        # No frame prefix means frames were not enabled
        return []

    try:
        paginator = ctx.s3.client.get_paginator("list_objects_v2")
        objects: list[dict[str, Any]] = []
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            objects.extend(page.get("Contents", []) or [])
        frame_files = [
            {"key": obj["Key"], "size_bytes": obj.get("Size", 0)}
            for obj in objects
            if obj["Key"] != prefix and not obj["Key"].endswith("/")
        ]

        if not frame_files:
            raise FrameValidationError(
                f"No frame files found at s3://{bucket}/{prefix}"
            )

        # Sort by key to ensure consistent ordering
        frame_files.sort(key=lambda f: f["key"])
        return frame_files

    except FrameValidationError:
        raise
    except Exception as e:
        raise FrameValidationError(
            f"Failed to list frame files at s3://{bucket}/{prefix}: {e}"
        ) from e


def extract_technical_metadata(
    ctx: NodeContext,
    proxy_metadata: dict,
    job_handle: dict,
    terminal_event_ref: str,
    plan_proxy_entry: dict | None = None,
    proxy_s3_uri: str = "",
) -> dict[str, Any]:
    """Extract technical metadata from the proxy file.

    Metadata is derived from:
    - HeadObject response (content_length)
    - Job handle metadata (codec, resolution, bitrate from submit config) —
      1.x flat fields, or the 2.x ``proxy_video`` plan entry when provided
    - Terminal event (MediaConvert job output details if available)

    Args:
        ctx: Node context.
        proxy_metadata: HeadObject response metadata.
        job_handle: Original job handle from submit node.
        terminal_event_ref: S3 URI of the terminal event JSON.
        plan_proxy_entry: The ``proxy_video`` output-plan entry (2.x handles),
            carrying ``codec`` / ``max_height`` / ``max_bitrate_kbps``.
        proxy_s3_uri: Resolved ``s3://`` URI of the proxy file. When the
            terminal event carries multiple outputs (2.x proxy + frame
            sequence), enrichment is restricted to the output whose
            ``outputFilePaths`` include this URI so the frame rendition's
            320px dimensions can never overwrite the proxy resolution.

    Returns:
        Dict with duration, resolution, codec, bitrate, and file_size.
    """
    metadata_from_handle = job_handle.get("metadata", {})
    plan = plan_proxy_entry or {}

    # Base metadata from what we know
    technical_metadata: dict[str, Any] = {
        "file_size_bytes": proxy_metadata.get("content_length", 0),
        "content_type": "video/mp4",
        "codec": plan.get("codec") or metadata_from_handle.get("video_codec", "H265"),
        # Resolution stays 0/0 until the terminal event supplies the ACTUAL
        # output dimensions (the plan's max_height is a bound, not a result).
        "resolution": {
            "width": metadata_from_handle.get("output_width", 0),
            "height": metadata_from_handle.get("output_height", 0),
        },
        "bitrate_kbps": plan.get("max_bitrate_kbps")
        or metadata_from_handle.get("max_bitrate_kbps", 0),
        "duration_seconds": metadata_from_handle.get("duration_seconds", 0),
    }

    # Try to read terminal event for richer metadata
    if terminal_event_ref and ctx.s3:
        try:
            terminal_event = _read_terminal_event(ctx, terminal_event_ref)
            if terminal_event:
                _enrich_metadata_from_event(
                    technical_metadata, terminal_event, proxy_s3_uri
                )
        except Exception:
            # Non-fatal: we proceed with what we have
            pass

    return technical_metadata


def _read_terminal_event(ctx: NodeContext, terminal_event_ref: str) -> dict | None:
    """Read the terminal event JSON from S3.

    Args:
        ctx: Node context with S3 helpers.
        terminal_event_ref: S3 URI of the terminal event.

    Returns:
        Parsed terminal event dict, or None if read fails.
    """
    try:
        content = ctx.s3.get_json(terminal_event_ref)
        return content
    except Exception:
        return None


def _enrich_metadata_from_event(
    metadata: dict[str, Any], terminal_event: dict, proxy_s3_uri: str = ""
) -> None:
    """Enrich technical metadata from the MediaConvert terminal event.

    MediaConvert completion events include output details like duration,
    resolution, and codec information.

    With multiple output groups (2.x proxy + frame sequence) every output
    reports its own ``videoDetails``, so enrichment must target the PROXY's
    output only — otherwise the frame rendition (last group in the event)
    would overwrite the proxy's resolution with its 320px frame dimensions.
    When ``proxy_s3_uri`` matches an output's ``outputFilePaths`` only that
    output is used; when nothing matches (1.x single-output events, or the
    convention-fallback key that never appeared in the event) every output
    is considered, preserving the 1.0.0 behavior.

    Args:
        metadata: Technical metadata dict to enrich in-place.
        terminal_event: Parsed terminal event from EventBridge.
        proxy_s3_uri: Resolved ``s3://`` URI of the proxy file.
    """
    detail = terminal_event.get("detail", {})
    output_details = detail.get("outputGroupDetails", [])

    outputs: list[dict[str, Any]] = []
    for group in output_details:
        outputs.extend(group.get("outputDetails", []) or [])

    if proxy_s3_uri:
        matching = [
            output
            for output in outputs
            if proxy_s3_uri in (output.get("outputFilePaths") or [])
        ]
        if matching:
            outputs = matching

    for output in outputs:
        video_details = output.get("videoDetails", {})
        if video_details:
            if video_details.get("widthInPx"):
                metadata["resolution"]["width"] = video_details["widthInPx"]
            if video_details.get("heightInPx"):
                metadata["resolution"]["height"] = video_details["heightInPx"]
        duration_ms = output.get("durationInMs")
        if duration_ms and duration_ms > 0:
            metadata["duration_seconds"] = duration_ms / 1000.0


def _whole_seconds(value: Any, default: int = 1) -> int:
    """Coerce a frame interval to a whole-second step for timecode arithmetic.

    ``frame_interval_seconds`` is an integer in the node's config schema, but a float
    can still reach here — from a hand-written pipeline config, or from an output-plan
    frame entry's ``interval_seconds`` — and ``f"{hours:02d}"`` raises on a float,
    failing the whole finalize over a cosmetic timecode.
    """
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        return default
    return seconds if seconds > 0 else default


def generate_frame_manifest(
    frame_files: list[dict[str, Any]],
    data_bucket: str,
    frame_prefix: str,
    source_asset_id: str,
    interval_seconds: int,
    frame_format: str = "JPEG",
    frame_width: int = 320,
) -> dict[str, Any]:
    """Generate frame manifest JSON listing all frame files with timestamps.

    Args:
        frame_files: List of frame file dicts with key and size_bytes.
        data_bucket: S3 bucket containing the frames.
        frame_prefix: S3 prefix for frame files.
        source_asset_id: Asset ID the frames belong to.
        interval_seconds: Interval between frames in seconds.
        frame_format: Image format (JPEG or PNG).
        frame_width: Width of frame images in pixels.

    Returns:
        Frame manifest dict with version, metadata, and frame entries.
    """
    # ``interval_seconds`` is echoed back unchanged (API contract); only the timecode
    # arithmetic uses the whole-second step.
    interval_step = _whole_seconds(interval_seconds)

    frames = []
    for index, frame_file in enumerate(frame_files):
        timecode_seconds = index * interval_step
        hours = timecode_seconds // 3600
        minutes = (timecode_seconds % 3600) // 60
        seconds = timecode_seconds % 60
        timecode = f"{hours:02d}:{minutes:02d}:{seconds:02d}:00"

        s3_uri = f"s3://{data_bucket}/{frame_file['key']}"
        frames.append(
            {
                "index": index,
                "timecode": timecode,
                "s3_uri": s3_uri,
                "size_bytes": frame_file.get("size_bytes", 0),
            }
        )

    return {
        "version": "1.0",
        "source_asset_id": source_asset_id,
        "total_frames": len(frames),
        "interval_seconds": interval_seconds,
        "format": frame_format,
        "width": frame_width,
        "frames": frames,
    }
