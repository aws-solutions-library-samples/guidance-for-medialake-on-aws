"""Per-output Representation registration for mediaconvert-submit 2.4+.

2.4.0: ``reframed_video`` outputs are **described**, not registered —
:func:`describe_reframed_outputs` returns one structured record per rendition
(URI, ratio, size, framing, crop, codec) for the ``register-renditions`` node,
which copies the bytes to durable storage and registers them as the pipeline
author chose (representations of the parent, or new derived assets).

On the completion leg, every ``proxy_video`` and ``audio_stem`` output in
the ladder is registered as its **own Representation** via
``ctx.assets.register_representation()`` (purposes ``proxy/viewing`` and
``stem/audio`` respectively) and every ``frame_sequence`` output is
registered as one Representation with a single
``frame_sequence`` component. Each registration is auto-stamped with
``producedBy.nodeRunId`` by the :class:`AssetAccessor`, so the
graph projector can join every rendition back onto this NodeRun. Bare
``{url}`` outputs remain a packaging-lint failure — components always
carry structured ``{uri, type, role}`` shapes.

"""

from __future__ import annotations

from typing import Any

__all__ = [
    "describe_reframed_outputs",
    "expected_output_uri",
    "register_output_representations",
]

_VIDEO_EXTENSION = {"MP4": ".mp4"}
_FRAME_EXTENSION = {"JPEG": ".jpg", "PNG": ".png"}
#: Audio stem extension by container (AAC ships in MP4, MP3 ships in RAW).
_AUDIO_EXTENSION = {"MP4": ".mp4", "RAW": ".mp3"}


def expected_output_uri(plan_entry: dict[str, Any], source_basename: str) -> str:
    """Compute the S3 URI MediaConvert writes for a plan entry.

    MediaConvert names each file ``{input_basename}{NameModifier}{ext}``
    under the output group destination. For frame sequences the URI is
    the destination prefix (many numbered files live under it).
    """
    bucket = plan_entry["output_bucket"]
    prefix = plan_entry["output_prefix"]
    if plan_entry["kind"] == "frame_sequence":
        return f"s3://{bucket}/{prefix}"
    if plan_entry["kind"] == "audio_stem":
        extension = _AUDIO_EXTENSION.get(plan_entry.get("container", "MP4"), ".mp4")
    else:
        extension = _VIDEO_EXTENSION.get(plan_entry.get("container", "MP4"), ".mp4")
    return f"s3://{bucket}/{prefix}{source_basename}{plan_entry['name_modifier']}{extension}"


def _match_actual_uri(
    plan_entry: dict[str, Any],
    actual_paths: list[str],
) -> str | None:
    """Find the terminal event's actual output path for a plan entry.

    The terminal event forwards ``outputFilePaths`` from all output
    groups; a path belongs to this entry when it lives under the entry's
    destination prefix.
    """
    wanted_prefix = f"s3://{plan_entry['output_bucket']}/{plan_entry['output_prefix']}"
    for path in actual_paths:
        if isinstance(path, str) and path.startswith(wanted_prefix):
            return path
    return None


def describe_reframed_outputs(
    output_plan: list[dict[str, Any]],
    *,
    source_basename: str,
    actual_output_paths: list[str] | None = None,
) -> list[dict[str, Any]]:
    """One structured record per ``reframed_video`` plan entry (2.4.0).

    The record is what ``register-renditions`` consumes: where the bytes are,
    what shape they have, and how they were framed — enough to register a
    representation (purpose ``proxy/reframe``, ``technical.reframe``) or a
    derived asset without re-reading the job.
    """
    actual_paths = actual_output_paths or []
    described: list[dict[str, Any]] = []
    for plan_entry in output_plan:
        if plan_entry.get("kind") != "reframed_video" or plan_entry.get("skipped"):
            continue
        uri = _match_actual_uri(plan_entry, actual_paths) or expected_output_uri(
            plan_entry, source_basename
        )
        described.append(
            {
                "index": plan_entry["index"],
                "kind": "reframed_video",
                "name": plan_entry["name"],
                "uri": uri,
                "bucket": plan_entry["output_bucket"],
                "container": plan_entry.get("container", "MP4"),
                "content_type": "video/mp4",
                "codec": plan_entry.get("codec", ""),
                "aspect_ratio": plan_entry.get("aspect_ratio", ""),
                "resolution": plan_entry.get("resolution", ""),
                "width": plan_entry.get("width"),
                "height": plan_entry.get("height"),
                "framing": plan_entry.get("framing") or {},
                "framing_label": plan_entry.get("framing_label", ""),
                "crop": plan_entry.get("crop"),
                "max_bitrate_kbps": plan_entry.get("max_bitrate_kbps"),
                "rate_control": plan_entry.get("rate_control", ""),
                "audio_codec": plan_entry.get("audio_codec", ""),
            }
        )
    return described


def register_output_representations(
    ctx: Any,
    *,
    output_plan: list[dict[str, Any]],
    source_asset_id: str,
    source_representation_id: str,
    source_basename: str,
    actual_output_paths: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Register one Representation per ladder output on the source asset.

    Args:
        ctx: Node execution context with a configured ``assets`` accessor.
        output_plan: Per-output plan captured at submit time (from
            ``job_handle.metadata.output_plan``).
        source_asset_id: The asset the renditions belong to.
        source_representation_id: The representation the renditions were
            derived from (lineage pointer), or ``""`` when unknown.
        source_basename: Input file basename (without extension) used by
            MediaConvert when naming outputs.
        actual_output_paths: ``outputFilePaths`` from the terminal event,
            when available. Entries matched by destination prefix win
            over the computed expected URI.

    Returns:
        A list of registration summaries, one per output, each with
        ``index``, ``kind``, ``name``, ``uri``, ``representation_id``
        and ``purposes``.

    Raises:
        RuntimeError: Propagated from ``register_representation`` when
            the Asset Service call fails.
        ValueError: If ``ctx.assets`` is not configured.
    """
    if ctx.assets is None:
        msg = "Asset accessor is not configured on the node context."
        raise ValueError(msg)

    derived_from = (
        {"representationId": source_representation_id} if source_representation_id else None
    )
    actual_paths = actual_output_paths or []

    registered: list[dict[str, Any]] = []
    for plan_entry in output_plan:
        if plan_entry.get("skipped"):
            # No output group was built for this entry (e.g. audio_stem on a
            # video-only source) — there are no bytes to register.
            continue
        uri = _match_actual_uri(plan_entry, actual_paths) or expected_output_uri(
            plan_entry, source_basename
        )

        if plan_entry["kind"] == "proxy_video":
            technical: dict[str, Any] = {
                "codec": plan_entry.get("codec", ""),
                "maxHeight": plan_entry.get("max_height", 0),
                "maxBitrateKbps": plan_entry.get("max_bitrate_kbps", 0),
                "container": plan_entry.get("container", "MP4"),
                "rateControl": plan_entry.get("rate_control", ""),
            }
            components = [
                {
                    "kind": "video",
                    "format": plan_entry.get("container", "MP4"),
                    # ComponentSlot.PRIMARY — the only slot single_file allows.
                    "role": "primary",
                    "locations": [ctx.assets.location(uri)],
                }
            ]
            purposes = ["proxy/viewing"]
            structure = "single_file"
        elif plan_entry["kind"] == "audio_stem":
            container = plan_entry.get("container", "MP4")
            technical = {
                "mediaType": "audio",
                "codec": plan_entry.get("audio_codec", "AAC"),
                "audioBitrateKbps": plan_entry.get("audio_bitrate_kbps", 0),
                "audioChannels": plan_entry.get("audio_channels", 0),
                "audioSampleRate": plan_entry.get("audio_sample_rate", 0),
                "container": container,
            }
            components = [
                {
                    "kind": "audio",
                    "format": container,
                    # ComponentSlot.PRIMARY — the only slot single_file allows.
                    "role": "primary",
                    "locations": [ctx.assets.location(uri)],
                }
            ]
            # ``stem/audio`` is the purpose transcription pipelines resolve
            # first. NOTE: this rendition is conformed to the job's video
            # timeline like every MediaConvert output (see config_model).
            purposes = ["stem/audio"]
            structure = "single_file"
        else:  # frame_sequence — one representation, one frame_sequence component
            technical = {
                "format": plan_entry.get("format", "JPEG"),
                "intervalSeconds": plan_entry.get("interval_seconds", 1),
                # A bounded raster (extreme source shape) is the size actually encoded.
                "width": (plan_entry.get("raster") or [plan_entry.get("width", 0)])[0],
            }
            frame_format = plan_entry.get("format", "JPEG")
            components = [
                {
                    "kind": "frame_sequence",
                    "format": frame_format,
                    # ComponentSlot.FRAMES — the sequence carried as a descriptor.
                    # ``index`` is the cue track, which this node does not write.
                    "role": "frames",
                    "locations": [ctx.assets.location(uri)],
                }
            ]
            purposes = ["still/filmstrip"]
            structure = "frame_sequence"

        result = ctx.assets.register_representation(
            source_asset_id,
            purposes=purposes,
            structure=structure,
            technical=technical,
            derived_from=derived_from,
            components=components,
        )

        registered.append(
            {
                "index": plan_entry["index"],
                "kind": plan_entry["kind"],
                "name": plan_entry["name"],
                "uri": uri,
                "representation_id": result.get("representation_id"),
                "purposes": result.get("purposes", purposes),
            }
        )

    return registered
