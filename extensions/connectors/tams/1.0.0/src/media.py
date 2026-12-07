"""What a TAMS Flow says about its media: codecs, picture, rate, segment length, liveness.

``codec_string`` and ``profile`` are the media service's ``_codec_string`` / ``_profile``
(``backend/src/media/api/routes/tams_playback.py`` in the reference implementation),
ported verbatim for H.264 and AAC, with one correction: TAMS states ``avg_bit_rate`` and
``max_bit_rate`` in units of 1000 bits per second, so ``bandwidth`` (bits per second, as
HLS ``BANDWIDTH`` takes it) is the declared rate times 1000 — unless the declared value is
already implausible as kbit/s (above :data:`MAX_PLAUSIBLE_KBPS`, 1 Gbit/s): a store that
writes bits per second (the AWS reference store does) is taken at its word.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

NANOS = 1_000_000_000

#: Assumed when a Flow's ``avc_parameters`` omit a field: High profile, level 3.1.
_AVC_DEFAULTS = {"profile": 100, "flags": 0, "level": 31}

#: A Flow container -> the asset's open ``classification.format``.
_CONTAINER_FORMATS = {
    "video/mp2t": "mpegts",
    "video/mp4": "mp4",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
    "audio/mpeg": "mp3",
}


#: A media Flow above 1 Gbit/s does not exist in practice; a declared rate above this,
#: read as kbit/s, is a store writing bits per second.
MAX_PLAUSIBLE_KBPS = 1_000_000


def bits_per_second(declared: int | float | None) -> int | None:
    """A Flow's declared bit rate as HLS ``BANDWIDTH`` (bits per second)."""
    if not declared:
        return None
    value = int(declared)
    return value if value > MAX_PLAUSIBLE_KBPS else value * 1000


def codec_string(members: Sequence[Any]) -> str:
    """``CODECS`` from the member flows' essence parameters.

    Only H.264 video and AAC audio. An unrecognised codec is simply omitted rather than
    guessed: a wrong CODECS string makes a player refuse the stream outright, which is
    worse than an absent one.
    """
    parts: list[str] = []
    for member in members:
        essence = member.essence_parameters or {}
        codec = str(member.codec or "")
        if codec == "video/h264":
            avc = essence.get("avc_parameters") or {}
            profile = int(avc.get("profile", _AVC_DEFAULTS["profile"]))
            flags = int(avc.get("flags", _AVC_DEFAULTS["flags"]))
            level = int(avc.get("level", _AVC_DEFAULTS["level"]))
            parts.append(f"avc1.{profile:02x}{flags:02x}{level:02x}")
        elif codec == "audio/aac":
            oti = int((essence.get("codec_parameters") or {}).get("mp4_oti", 2))
            parts.append(f"mp4a.40.{oti}")
    return ",".join(parts)


def profile(segment_flow: Any, members: Sequence[Any]) -> dict[str, Any]:
    """``codecs``, picture size, frame rate and bandwidth of one track.

    ``segment_flow`` is the Flow whose segments the track plays (read by id, for its bit
    rates); ``members`` are the Flows whose essence parameters describe it — a muxed
    Flow's collection members, or a split track's own Flow.
    """
    video = next((m for m in members if str(m.format).endswith(":video")), None)
    essence = (video.essence_parameters if video else {}) or {}
    rate = essence.get("frame_rate") or {}
    frame_rate = None
    try:
        denominator = float(rate.get("denominator", 1) or 1)
        frame_rate = float(rate["numerator"]) / denominator if denominator else None
    except (KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError):
        frame_rate = None
    rate_kbps = None
    if segment_flow is not None:
        rate_kbps = segment_flow.max_bit_rate or segment_flow.avg_bit_rate
    return {
        "codecs": codec_string(members),
        "width": essence.get("frame_width"),
        "height": essence.get("frame_height"),
        "frameRate": frame_rate,
        "bandwidth": bits_per_second(rate_kbps),
    }


def segment_duration_ns(definition: Any, *, fallback_span_ns: int | None) -> int | None:
    """The Flow's declared ``segment_duration`` in nanoseconds, else an observed span."""
    declared = getattr(definition, "segment_duration", None) if definition is not None else None
    if declared is not None:
        try:
            numerator = int(declared["numerator"])
            denominator = int(declared.get("denominator", 1) or 1)
            if numerator > 0 and denominator > 0:
                return (numerator * NANOS) // denominator
        except (KeyError, TypeError, ValueError):
            pass
    if fallback_span_ns and fallback_span_ns > 0:
        return fallback_span_ns
    return None


def newest_update(flows: Sequence[Any]) -> datetime | None:
    """The newest ``segments_updated`` among ``flows``."""
    stamps = [f.segments_updated for f in flows if f.segments_updated is not None]
    return max(stamps) if stamps else None


def is_quiet(segments_updated: datetime | None, *, now: datetime, after_seconds: int) -> bool:
    """Nothing new for ``after_seconds``, measured from the store's ``segments_updated``.

    Unknown is never quiet: a source whose store cannot say when it last grew is not
    declared complete on a guess.
    """
    if segments_updated is None:
        return False
    return (now - segments_updated).total_seconds() >= after_seconds


def media_type_of(topology: Any) -> str:
    """``video`` when the source carries a picture, else ``audio``."""
    for flow in topology.required_flows:
        role = getattr(flow.role, "value", str(flow.role))
        if role == "primary_video" or "video" in str(flow.format):
            return "video"
        params = flow.essence_parameters or {}
        if role == "collector" and (
            str(flow.container or "").startswith("video/")
            or any(params.get(key) for key in ("height", "frame_height", "width", "frame_width"))
        ):
            return "video"
    return "audio"


def format_of(topology: Any) -> str | None:
    """The asset's format: the anchoring Flow's container, if recognised."""
    anchor = topology.required_flows[0]
    return _CONTAINER_FORMATS.get(str(anchor.container or "").lower())


def presigned_expiry(url: str) -> str | None:
    """The presigned URL's own expiry (``X-Amz-Date`` + ``X-Amz-Expires``) as ISO-8601.

    ``None`` rather than a guess when the URL is not a SigV4 presign.
    """
    from datetime import UTC, timedelta

    try:
        params = parse_qs(urlsplit(url).query)
        signed_at = (params.get("X-Amz-Date") or params.get("x-amz-date") or [""])[0]
        expires_in = (params.get("X-Amz-Expires") or params.get("x-amz-expires") or [""])[0]
        if not signed_at or not expires_in:
            return None
        issued = datetime.strptime(signed_at, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        expiry = issued + timedelta(seconds=int(expires_in))
    except (TypeError, ValueError):
        return None
    return expiry.isoformat().replace("+00:00", "Z")
