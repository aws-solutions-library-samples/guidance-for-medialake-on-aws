"""stage-media-range 2.1.0 — stage one range of an asset's media for the nodes after it.

2.1.0 adds ``audioFormat``: ``m4a`` (the default, 2.0.0's mono 16 kHz AAC stem) or
``wav``, the same stem as 16-bit PCM in ``audio.wav``. The speaker voiceprint model reads
only 16 kHz mono PCM WAV (``onnx-audio-inference``'s ``audio_io`` refuses anything else),
and ``audio-normalize`` would publish every range's WAV into the managed Derived bucket of
the asset; staged here, the WAV stays in the step's artifact folder and expires with the
execution. ``alignAudioToRange`` cuts the stem to exactly the range (time 0 is the range's
start: a leading part of the first stored segment is cut, a leading hole is silence, the
end is padded or cut), so a caller that timed utterances against the range can address
the file without the placement arithmetic. A file asset's stem is already cut to the
range. Everything else is 2.0.0's.

2.0.0 removes ``registerAs`` and the ``registered`` output: a staged range is never
registered as a representation of the asset. A derived asset of a live source plays its
origin over its range, or its own store Source when the connector writes one (live-source), so nothing turns its range into a managed file any more.
Everything else is 1.0.1's.


1.0.1: reads nothing from the asset when the trigger carries ``timeline_start``,
``live`` and ``derived`` (``MediaWindowReady`` does, once declared as event_params): a
window pipeline then costs the assets service no read per window (R9). A trigger
without them (an older template, a Map over Plan Time Windows) falls back to
``GET /assets/{id}?fields=core`` — one item, never the asset's tree.

The entry node of a window pipeline, right after a ``service-event-trigger`` on the
assets service's ``MediaWindowReady`` (whose ``event_params`` put ``asset_id``,
``source_asset_id``, ``range`` and ``window_id`` on this node's input), or any node that
needs a bounded stretch of an asset's media as files. It knows no store:

* **A live source** (the asset, or the source it was derived from, has a ``source``
  location) is read through the owning connector's generic read route
  (``POST /connectors/{id}/sources/{ref}/read``): the segments covering the range, per
  track, with the store's presigned URLs. Each object is downloaded with no credential
  and, when the track's container is MPEG-TS, refused unless it is whole packets
  (:mod:`mpeg_ts`). ffmpeg's concat demuxer then places every segment at its own
  position on the source's timeline (each entry's declared duration reaches to the
  next segment's start, so a hole is silence and an encoder restart cannot slide one
  segment onto another).
* **A file asset** is resolved to a playable URL (``POST /assets/{id}/resolve``) and the
  range is cut out of it with ffmpeg.

Either way the outputs are the same: ``audio.m4a`` (mono 16 kHz AAC — speech recognition
refuses MPEG-TS) and/or ``clip.mp4`` (picture with sound), as the ``stage`` option asks,
each **placed**: its time 0 is the start of the media it covers, and the output says
where that lies on the subject asset's timeline (whose time 0 is its
``mediaTimeline.start``, else 0 for a file) and which slice of it the range is. A writer
(``update-asset-metadata`` / ``store-embeddings`` slice writes) moves range-relative
results with those numbers; nothing in the pipeline does arithmetic.

A derived asset (an hour of a live source) has no media of its own: the range is read
from its source, and placed on the derived asset's timeline. Without a range of its own
(no trigger range, no ``rangeSeconds``) such an asset stages its whole derivation range.

"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from node_middleware import (
        NodeContext,
        NodeContractError,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        TransientFetchError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda, without the layer on the path
    import sys

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeContractError,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        TransientFetchError,
        node_handler,
    )

from medialake_node_core.service_urls import ServicePaths, base_url_configured, service_url
from mpeg_ts import InvalidMpegTs, packet_count

NS = 1_000_000_000
_NS_TEXT = re.compile(r"^(0|[1-9][0-9]{0,24})$")

#: What the ``stage`` option may ask for.
STAGES = ("both", "audio", "video")
#: Read-route track roles: one muxed track carries picture and sound.
ROLE_MUXED = "muxed"
ROLE_VIDEO = "video"
ROLE_AUDIO = "audio"
#: Where a file asset's media is read from, best first.
FILE_ACCEPTS = ["source/original", "proxy/viewing", "master/mezzanine"]

MAX_SEGMENTS_PER_TRACK = 1500
MAX_OBJECT_BYTES = 256 * 1024 * 1024
#: The whole range's downloaded objects, kept inside the 10 GiB of /tmp (Lambda's
#: maximum) so the remuxed clip, about the same size as its segments, and the audio
#: stem fit beside them. An hour of 1080p from a store is about 2.7 GB. Longer ranges
#: need a container runtime, not a bigger Lambda.
MAX_RANGE_BYTES = 4608 * 1024 * 1024
MEDIA_TIMEOUT_SECONDS = 60.0
#: An hour's concat copy plus its audio stem encode, inside the 900 s Lambda timeout.
FFMPEG_TIMEOUT_SECONDS = 420
READ_MAX_BYTES = 16 * 1024 * 1024


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------


def _ns(value: Any, name: str) -> int:
    text = str(value)
    if not _NS_TEXT.match(text):
        raise NodeContractError(f"{name} is not nanoseconds as a decimal string: {value!r}")
    return int(text)


def _seconds(ns: int) -> float:
    return round(ns / NS, 9)


# ---------------------------------------------------------------------------
# The range, from the trigger (or the configuration)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Range:
    start: int
    end: int
    window_id: str | None
    source_asset_id: str | None


@dataclass(frozen=True)
class Placement:
    """What a window pipeline needs to stage a range without reading the asset: the
    subject's timeline zero, whether its media is read through a connector, and the
    connector + source to read from. Built from the trigger's event params when they
    carry it, else from one ``fields=core`` read of the subject (and of its source,
    when derived)."""

    origin: int
    live: bool
    derived: bool
    source_asset_id: str | None
    connector_id: str
    source_ref: str


def _placement_from_params(params: dict[str, Any], asset_id: str) -> Placement | None:
    """The placement the trigger carries, or ``None`` when it does not (1.0.0 templates
    declared neither ``timeline_start`` nor ``live``)."""
    if not isinstance(params, dict):
        return None
    start, live = params.get("timeline_start"), params.get("live")
    if start in (None, "") or not isinstance(live, bool):
        return None
    source_asset_id = str(params.get("source_asset_id") or "") or None
    if source_asset_id == asset_id:
        source_asset_id = None
    derived = params.get("derived")
    return Placement(
        origin=_ns(start, "timeline_start"),
        live=live,
        derived=bool(derived) if isinstance(derived, bool) else source_asset_id is not None,
        source_asset_id=source_asset_id,
        connector_id=str(params.get("connector_id") or ""),
        source_ref=str(params.get("source_ref") or ""),
    )


def _placement_from_assets(ctx: NodeContext, asset_id: str, rng: Range) -> tuple[Placement, Range]:
    """The fallback: the subject's core (one item) and, for a derived asset, its
    source's core — for the connector and source ref the media is read through."""
    asset = read_asset_core(ctx, asset_id)
    origin = _origin(asset)
    rng = _absolute(rng, origin, asset)
    source_asset_id = str(asset.get("sourceAssetId") or rng.source_asset_id or "")
    if source_asset_id == asset_id:
        source_asset_id = ""
    source = read_asset_core(ctx, source_asset_id) if source_asset_id else asset
    return (
        Placement(
            origin=origin,
            live=bool(source.get("sourceRef")),
            derived=bool(source_asset_id),
            source_asset_id=source_asset_id or None,
            connector_id=str(source.get("connectorId") or ""),
            source_ref=str(source.get("sourceRef") or ""),
        ),
        rng,
    )


def _range(params: dict[str, Any], config: dict[str, Any]) -> Range:
    """The range to stage: the trigger's ``range`` (ns), else ``rangeSeconds`` from the
    configuration (seconds on the asset's timeline, resolved against its origin later)."""
    raw = params.get("range") if isinstance(params, dict) else None
    if isinstance(raw, dict) and "start" in raw and "end" in raw:
        start, end = _ns(raw["start"], "range.start"), _ns(raw["end"], "range.end")
        if end <= start:
            raise NodeContractError("range.end must be after range.start")
        return Range(
            start=start,
            end=end,
            window_id=str(params.get("window_id") or "") or None,
            source_asset_id=str(params.get("source_asset_id") or "") or None,
        )
    seconds = config.get("rangeSeconds")
    if seconds in (None, "", {}):
        return Range(start=-1, end=-1, window_id=None, source_asset_id=None)  # the asset's own
    if isinstance(seconds, dict) and seconds.get("start") is not None and seconds.get("end"):
        try:
            start_s, end_s = float(seconds["start"]), float(seconds["end"])
        except (TypeError, ValueError):
            raise NodeContractError("rangeSeconds.start and .end must be numbers") from None
        if end_s <= start_s or start_s < 0:
            raise NodeContractError("rangeSeconds.end must be after a non-negative start")
        # Marked relative: resolved against the asset's origin once it is known.
        return Range(
            start=-int(start_s * NS) - 1,
            end=-int(end_s * NS) - 1,
            window_id=None,
            source_asset_id=None,
        )
    raise NodeContractError("rangeSeconds must be {start, end} in seconds")


def _absolute(rng: Range, origin: int, asset: dict[str, Any]) -> Range:
    """A configuration range (seconds from the asset's origin) as positions; with no
    range at all, a derived asset's whole derivation range."""
    if rng.start >= 0:
        return rng
    if rng.start == -1 and rng.end == -1:
        derivation = asset.get("derivation") if isinstance(asset.get("derivation"), dict) else {}
        span = derivation.get("range") if isinstance(derivation.get("range"), dict) else {}
        if span.get("start") and span.get("end"):
            return Range(
                start=_ns(span["start"], "derivation.range.start"),
                end=_ns(span["end"], "derivation.range.end"),
                window_id=None,
                source_asset_id=str(asset.get("sourceAssetId") or "") or None,
            )
        raise NodeContractError(
            "stage-media-range needs a range: follow a MediaWindowReady trigger whose "
            "event_params declare range {start, end} (nanoseconds), set rangeSeconds "
            "{start, end}, or run on a derived asset (whose derivation range is staged)"
        )
    return Range(
        start=origin + (-rng.start - 1),
        end=origin + (-rng.end - 1),
        window_id=rng.window_id,
        source_asset_id=rng.source_asset_id,
    )


def _subject_asset_id(ctx: NodeContext, params: dict[str, Any], data: dict[str, Any]) -> str:
    if isinstance(params, dict) and params.get("asset_id"):
        return str(params["asset_id"])
    subjects = [a for a in (getattr(ctx, "subject_asset_ids", None) or []) if a]
    if len(subjects) == 1:
        return str(subjects[0])
    if data.get("assetId"):
        return str(data["assetId"])
    raise NodeContractError(
        "the run names no single subject asset; a MediaWindowReady carries the asset the "
        "window belongs to as detail.asset_id"
    )


# ---------------------------------------------------------------------------
# The assets service
# ---------------------------------------------------------------------------


def _assets_base(ctx: NodeContext) -> str:
    base = os.environ.get("ASSET_SERVICE_URL", "").rstrip("/")
    if not base or ctx.http is None:
        raise NodePermanentError("stage-media-range needs the Asset Service (ASSET_SERVICE_URL)")
    return base


def _read_url(ctx: NodeContext, connector_id: str, source_ref: str) -> str:
    """The connectors read route, built on ``PLATFORM_API_BASE_URL`` the one sanctioned
    way. The variable is the gateway's full invoke URL INCLUDING the ``/v1`` stage, so a
    path appended by hand with its own ``/v1`` lands on ``/v1/v1/connectors/...`` and the
    gateway answers 404 — which read as "the connector does not watch the source"."""
    if ctx.http is None or not base_url_configured():
        raise NodePermanentError("stage-media-range needs the platform API (PLATFORM_API_BASE_URL)")
    return service_url(
        ServicePaths.CONNECTORS,
        f"{urllib.parse.quote(connector_id, safe='')}/sources/"
        f"{urllib.parse.quote(source_ref, safe='')}/read",
    )


def read_asset_core(ctx: NodeContext, asset_id: str) -> dict[str, Any]:
    """``GET /assets/{id}?fields=core``: the asset's own fields from one item — its
    timeline, source ref, connector and derivation — never its tree (R5)."""
    quoted = urllib.parse.quote(asset_id, safe="")
    response = ctx.http.get(f"{_assets_base(ctx)}/v1/assets/{quoted}?fields=core")
    status = getattr(response, "status_code", None)
    if status == 404:
        raise NodePermanentError(f"asset {asset_id} does not exist")
    if status != 200:
        raise NodeTransientError(f"the Asset Service answered {status} for asset {asset_id}")
    data = (response.json() or {}).get("data") or {}
    if not isinstance(data, dict):
        raise NodeTransientError(f"the Asset Service answered no asset for {asset_id}")
    return data


def _origin(asset: dict[str, Any]) -> int:
    """Time 0 of the asset's timeline: ``mediaTimeline.start``; 0 for a file."""
    timeline = asset.get("mediaTimeline") or {}
    start = timeline.get("start")
    return _ns(start, "mediaTimeline.start") if start else 0


# ---------------------------------------------------------------------------
# A live source, through the connector's read route
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Segment:
    """One stored segment: its span on the source's timeline (ns) and where its bytes are."""

    segment_id: str
    start: int
    end: int
    url: str


@dataclass(frozen=True)
class StagedTrack:
    track_id: str
    role: str
    container: str | None
    segments: tuple[Segment, ...]
    files: tuple[Path, ...]
    byte_count: int

    @property
    def covered_start(self) -> int:
        return self.segments[0].start

    @property
    def covered_end(self) -> int:
        return self.segments[-1].end


def read_range(
    ctx: NodeContext, connector_id: str, source_ref: str, rng: Range
) -> list[dict[str, Any]]:
    """The read route's tracks for the range (segments with presigned URLs)."""
    url = _read_url(ctx, connector_id, source_ref)
    body = {"window": {"kind": "range", "start": str(rng.start), "end": str(rng.end)}}
    response = ctx.http.post(url, json=body)
    status = getattr(response, "status_code", None)
    if status in (401, 403):
        raise NodePermanentError(
            f"the connectors service refused the read ({status}): the pipeline-node identity "
            "needs connectors.sources:read-range"
        )
    if status == 404:
        raise NodePermanentError(
            f"connector {connector_id} does not watch source {source_ref} (or does not exist)"
        )
    if status == 409:
        raise NodeTransientError("the source's media is not readable yet; retried")
    if status is None or status >= 500 or status == 429 or status == 504:
        raise NodeTransientError(f"the connector's worker answered {status} for the read")
    if status != 200:
        raise NodePermanentError(f"the connectors service answered {status} for the read")
    data = (response.json() or {}).get("data") or {}
    tracks = data.get("tracks")
    if not isinstance(tracks, list) or not tracks:
        raise NodeTransientError("the source has no readable track over the range yet")
    for warning in data.get("warnings") or []:
        if warning == "RANGE_TRUNCATED":
            raise NodePermanentError(
                "the range holds more segments than one read answers; use a shorter window"
            )
    return tracks


def _segments(track: dict[str, Any], rng: Range) -> list[Segment]:
    out: dict[tuple[int, str], Segment] = {}
    for item in track.get("segments") or []:
        if not isinstance(item, dict) or not item.get("url"):
            raise NodePermanentError("the read answered a segment without a URL")
        start, end = _ns(item.get("start"), "segment.start"), _ns(item.get("end"), "segment.end")
        if end <= start:
            raise NodePermanentError("the read answered a segment with no span")
        url = str(item["url"])
        if urllib.parse.urlsplit(url).scheme != "https":
            raise NodePermanentError("a segment URL is not https")
        if end > rng.start and start < rng.end:
            out[(start, str(item.get("id") or ""))] = Segment(
                str(item.get("id") or ""), start, end, url
            )
    segments = [out[k] for k in sorted(out)]
    if len(segments) > MAX_SEGMENTS_PER_TRACK:
        raise NodePermanentError(f"more than {MAX_SEGMENTS_PER_TRACK} segments in one range")
    if not segments:
        raise NodeTransientError(
            f"track {track.get('trackId')!r} has no segment in [{rng.start}, {rng.end}) yet"
        )
    for before, after in zip(segments, segments[1:], strict=False):
        if after.start < before.end:
            raise NodePermanentError(
                f"track {track.get('trackId')!r} segments {before.segment_id!r} and "
                f"{after.segment_id!r} overlap"
            )
    return segments


def holes_of(segments: tuple[Segment, ...] | list[Segment], rng: Range) -> list[tuple[int, int]]:
    """Spans inside the range no segment covers (edges included)."""
    holes: list[tuple[int, int]] = []
    cursor = rng.start
    for segment in segments:
        if segment.start > cursor:
            holes.append((cursor, min(segment.start, rng.end)))
        cursor = max(cursor, segment.end)
    if cursor < rng.end:
        holes.append((cursor, rng.end))
    return [(a, b) for a, b in holes if b > a]


def _is_mpeg_ts(container: str | None) -> bool:
    """Whether a track's container is MPEG-TS (the default when the store names none)."""
    if container is None:
        return True
    lowered = container.lower()
    return "mp2t" in lowered or "mpegts" in lowered


def download(
    ctx: NodeContext,
    track: dict[str, Any],
    segments: list[Segment],
    work: Path,
    budget: list[int],
) -> StagedTrack:
    media_http = ctx.external_http.with_options(timeout=MEDIA_TIMEOUT_SECONDS)
    container = str(track.get("container") or "") or None
    role = str(track.get("role") or "")
    files: list[Path] = []
    total = 0
    for index, segment in enumerate(segments):
        response = media_http.get(segment.url, max_bytes=MAX_OBJECT_BYTES)
        if response.status in (403, 404):
            # A presigned URL that expired or an object retention removed: the next
            # attempt reads the range again and gets fresh URLs.
            raise TransientFetchError(
                f"segment {segment.segment_id!r} answered {response.status} at its URL"
            )
        if not response.ok:
            if response.status == 429 or response.status >= 500:
                raise TransientFetchError(f"the store answered {response.status} for a segment")
            raise NodePermanentError(f"the store answered {response.status} for a segment")
        if _is_mpeg_ts(container):
            try:
                packet_count(response.body)
            except InvalidMpegTs as exc:
                raise NodePermanentError(
                    f"segment {segment.segment_id!r} is not MPEG-TS: {exc}"
                ) from None
        budget[0] -= len(response.body)
        if budget[0] < 0:
            raise NodePermanentError(f"the range's media exceeds {MAX_RANGE_BYTES} bytes")
        path = work / f"{role or 'track'}-{index:04d}.seg"
        path.write_bytes(response.body)
        files.append(path)
        total += len(response.body)
    return StagedTrack(
        track_id=str(track.get("trackId") or ""),
        role=role,
        container=container,
        segments=tuple(segments),
        files=tuple(files),
        byte_count=total,
    )


# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------


def _ffmpeg_exe() -> str:
    import imageio_ffmpeg  # noqa: PLC0415 — provided by the ffmpeg-python layer

    return imageio_ffmpeg.get_ffmpeg_exe()


def concat_list(track: StagedTrack) -> str:
    """An ffmpeg concat list placing every segment at its own position.

    The declared ``duration`` of each entry is the distance to the NEXT segment's
    start (its own span plus any hole after it), and the concat demuxer starts every
    file where the previous declared duration ended — so a segment's position comes
    from the source's timeline, never from the timestamps inside its object.
    """
    lines = ["ffconcat version 1.0"]
    for index, (segment, path) in enumerate(zip(track.segments, track.files, strict=True)):
        following = (
            track.segments[index + 1].start if index + 1 < len(track.segments) else segment.end
        )
        escaped = str(path).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
        lines.append(f"duration {_seconds(following - segment.start):.9f}")
    return "\n".join(lines) + "\n"


def run_ffmpeg(args: list[str]) -> None:
    try:
        result = subprocess.run(  # noqa: S603 — fixed argv, no shell
            [_ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", *args],
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise NodeTransientError("ffmpeg did not finish within its budget") from None
    if result.returncode != 0:
        tail = (result.stderr or "").strip().splitlines()[-6:]
        raise NodePermanentError("ffmpeg could not stage the range: " + " | ".join(tail))


#: Mono 16 kHz is what speech recognition reads; resampling across holes keeps the stem
#: one continuous timeline (silence where the store had nothing).
AUDIO_STEM_ARGS = [
    "-vn", "-sn", "-dn",
    "-af", "aresample=async=1:first_pts=0",
    "-ac", "1", "-ar", "16000",
    "-c:a", "aac", "-b:a", "64k",
    "-map_metadata", "-1",
    "-movflags", "+faststart",
    "-f", "mp4",
]  # fmt: skip

CLIP_AUDIO_ARGS = [
    "-af", "aresample=async=1",
    "-c:a", "aac", "-b:a", "128k",
    "-map_metadata", "-1",
    "-movflags", "+faststart",
    "-f", "mp4",
]  # fmt: skip


#: The same stem as 16-bit PCM WAV: what the speaker voiceprint model reads.
WAV_STEM_ARGS = [
    "-vn", "-sn", "-dn",
    "-af", "aresample=async=1:first_pts=0",
    "-ac", "1", "-ar", "16000",
    "-c:a", "pcm_s16le",
    "-map_metadata", "-1",
    "-f", "wav",
]  # fmt: skip

#: ``audioFormat`` -> (file name, content type, ffmpeg output arguments).
AUDIO_FORMATS: dict[str, tuple[str, str, list[str]]] = {
    "m4a": ("audio.m4a", "audio/mp4", AUDIO_STEM_ARGS),
    "wav": ("audio.wav", "audio/wav", WAV_STEM_ARGS),
}


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes")


def _audio_format(ctx: NodeContext) -> str:
    value = str((ctx.config or {}).get("audioFormat") or "m4a").strip().lower()
    if value not in AUDIO_FORMATS:
        raise NodeContractError(
            f"audioFormat must be one of {sorted(AUDIO_FORMATS)}, not {value!r}"
        )
    return value


def _concat_input(track: StagedTrack, work: Path) -> list[str]:
    listing = work / f"{track.role or track.track_id}.ffconcat"
    listing.write_text(concat_list(track))
    return ["-f", "concat", "-safe", "0", "-i", str(listing)]


def aligned_args(args: list[str], *, trim_s: float, pad_ms: float, duration_s: float) -> list[str]:
    """``args`` with the stem cut to exactly the range: time 0 is the range's start.

    The stored segments covering a range start at or before it (``trim_s`` is cut off
    the front) or, after a hole, after it (``pad_ms`` of silence goes in front); the end
    is padded or cut to ``duration_s``. The resampler stays first so holes inside stay
    silence on one continuous timeline.
    """
    out = list(args)
    position = out.index("-af") + 1
    chain = [out[position]]
    if trim_s > 0:
        chain.append(f"atrim=start={trim_s:.6f}")
        chain.append("asetpts=PTS-STARTPTS")
    if pad_ms > 0:
        chain.append(f"adelay={pad_ms:.3f}:all=1")
    chain.append("apad")
    chain.append(f"atrim=duration={duration_s:.6f}")
    out[position] = ",".join(chain)
    return out


def stage_audio_from_segments(
    track: StagedTrack, work: Path, audio_format: str = "m4a", align: Range | None = None
) -> Path:
    name, _type, args = AUDIO_FORMATS[audio_format]
    if align is not None:
        args = aligned_args(
            args,
            trim_s=max(0.0, _seconds(align.start - track.covered_start)),
            pad_ms=max(0.0, _seconds(track.covered_start - align.start) * 1000.0),
            duration_s=_seconds(align.end - align.start),
        )
    out = work / name
    run_ffmpeg([*_concat_input(track, work), "-map", "0:a:0", *args, str(out)])
    return out


def stage_clip_from_segments(video: StagedTrack, audio: StagedTrack | None, work: Path) -> Path:
    """The picture stream-copied, with sound: the muxed track's own, or the split audio
    track shifted by where it starts relative to the video."""
    out = work / "clip.mp4"
    args = _concat_input(video, work)
    if audio is not None:
        shift = _seconds(audio.covered_start - video.covered_start)
        args += ["-itsoffset", f"{shift:.9f}", *_concat_input(audio, work)]
        args += ["-map", "0:v:0", "-map", "1:a:0"]
    else:
        args += ["-map", "0:v:0", "-map", "0:a:0?"]
    args += ["-c:v", "copy", *CLIP_AUDIO_ARGS, str(out)]
    run_ffmpeg(args)
    return out


def stage_audio_from_file(
    url: str, start_s: float, duration_s: float, work: Path, audio_format: str = "m4a"
) -> Path:
    name, _type, args = AUDIO_FORMATS[audio_format]
    out = work / name
    run_ffmpeg(
        [
            "-ss",
            f"{start_s:.6f}",
            "-t",
            f"{duration_s:.6f}",
            "-i",
            url,
            "-map",
            "0:a:0",
            *args,
            str(out),
        ]
    )
    return out


def stage_clip_from_file(url: str, start_s: float, duration_s: float, work: Path) -> Path:
    """A frame-accurate cut: the picture is re-encoded (a stream copy could only start
    on a keyframe, and the clip's time 0 must be the range's start)."""
    out = work / "clip.mp4"
    run_ffmpeg(
        [
            "-ss",
            f"{start_s:.6f}",
            "-t",
            f"{duration_s:.6f}",
            "-i",
            url,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-vf",
            "scale='min(1280,iw)':-2",
            "-pix_fmt",
            "yuv420p",
            *CLIP_AUDIO_ARGS,
            str(out),
        ]  # fmt: skip
    )
    return out


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


WORK_PREFIX = "stage-media-range-"


def _clear_stale_work() -> None:
    """Remove work folders an earlier invocation in this container left behind.

    ``TemporaryDirectory`` cleans up on return and on an exception, but not when the
    runtime is killed (``Runtime.OutOfMemory``, a timeout): the container is reused with
    /tmp as it was, and an hour's leftovers (several GB) made the retry fail with
    ``No space left on device``. One invocation runs per container at a time, so any
    folder of ours that exists when this one starts is stale.
    """
    for stale in Path(tempfile.gettempdir()).glob(f"{WORK_PREFIX}*"):
        shutil.rmtree(stale, ignore_errors=True)


def _artifact(ctx: NodeContext, path: Path, name: str, content_type: str) -> dict[str, str]:
    # Streamed from disk in parts: an hour's clip is ~2.7 GB, more than the function's
    # memory, and reading it into ``bytes`` for ``save_artifact`` ran it out of memory.
    # The URI is the step's own artifact folder, inside the execution prefix.
    uri = ctx.s3.node_artifact_uri(ctx.instance_id, name)
    bucket, _, key = uri.removeprefix("s3://").partition("/")
    ctx.s3.client.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": content_type})
    return {"uri": uri, "bucket": bucket, "key": key}


def _placed(start: int, end: int, origin: int, segment_count: int) -> dict[str, Any]:
    return {
        "offset_seconds": _seconds(start - origin),
        "duration_seconds": _seconds(end - start),
        "covered_start": str(start),
        "covered_end": str(end),
        "segment_count": segment_count,
    }


def _stage(ctx: NodeContext) -> str:
    stage = str((ctx.config or {}).get("stage") or "both")
    if stage not in STAGES:
        raise NodeContractError(f"stage must be one of {STAGES}, not {stage!r}")
    return stage


def _tracks_by_role(tracks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_role: dict[str, dict[str, Any]] = {}
    for track in tracks:
        role = str(track.get("role") or "")
        if role in (ROLE_MUXED, ROLE_VIDEO, ROLE_AUDIO) and role not in by_role:
            by_role[role] = track
    if not by_role:
        raise NodePermanentError(
            f"the read answered no muxed, video or audio track ({[t.get('role') for t in tracks]})"
        )
    return by_role


def _stage_source(
    ctx: NodeContext,
    *,
    source: dict[str, Any],
    rng: Range,
    origin: int,
    stage: str,
    work: Path,
    audio_format: str = "m4a",
    align_audio: bool = False,
) -> dict[str, Any]:
    connector_id = str(source.get("connectorId") or "")
    source_ref = str(source.get("sourceRef") or "")
    if not connector_id or not source_ref:
        raise NodePermanentError(
            f"asset {source.get('assetId')!r} is a live source but names no connector and sourceRef"
        )
    by_role = _tracks_by_role(read_range(ctx, connector_id, source_ref, rng))
    need_video = stage in ("both", "video")
    need_audio = stage in ("both", "audio")
    wanted: list[dict[str, Any]] = []
    if ROLE_MUXED in by_role:
        wanted.append(by_role[ROLE_MUXED])
    else:
        if need_video and ROLE_VIDEO in by_role:
            wanted.append(by_role[ROLE_VIDEO])
        if (need_audio or need_video) and ROLE_AUDIO in by_role:
            wanted.append(by_role[ROLE_AUDIO])
    budget = [MAX_RANGE_BYTES]
    staged: dict[str, StagedTrack] = {}
    for track in wanted:
        staged[str(track.get("role"))] = download(ctx, track, _segments(track, rng), work, budget)

    muxed = staged.get(ROLE_MUXED)
    video = muxed or staged.get(ROLE_VIDEO)
    audio = muxed or staged.get(ROLE_AUDIO)
    audio_out: dict[str, Any] | None = None
    video_out: dict[str, Any] | None = None
    audio_name, audio_type, _args = AUDIO_FORMATS[audio_format]
    if need_audio and audio is not None:
        path = stage_audio_from_segments(
            audio, work, audio_format, align=rng if align_audio else None
        )
        start, end = (
            (rng.start, rng.end) if align_audio else (audio.covered_start, audio.covered_end)
        )
        audio_out = {
            **_artifact(ctx, path, audio_name, audio_type),
            **_placed(start, end, origin, len(audio.segments)),
        }
    if need_video and video is not None:
        path = stage_clip_from_segments(video, None if muxed else staged.get(ROLE_AUDIO), work)
        video_out = {
            **_artifact(ctx, path, "clip.mp4", "video/mp4"),
            **_placed(video.covered_start, video.covered_end, origin, len(video.segments)),
            "has_audio": audio is not None,
        }
    primary = video if video is not None else audio
    holes = holes_of(primary.segments, rng) if primary is not None else []
    return {
        "media": "source",
        "_local": {
            "audio": str(work / audio_name) if audio_out else None,
            "video": str(work / "clip.mp4") if video_out else None,
        },
        "audio": audio_out,
        "video": video_out,
        "holes": [{"start": str(a), "end": str(b)} for a, b in holes],
        "tracks": [
            {
                "track_id": t.track_id,
                "role": t.role,
                "container": t.container,
                "segment_count": len(t.segments),
                "byte_count": t.byte_count,
            }
            for t in staged.values()
        ],
    }


def _stage_file(
    ctx: NodeContext,
    *,
    asset_id: str,
    rng: Range,
    origin: int,
    stage: str,
    work: Path,
    audio_format: str = "m4a",
) -> dict[str, Any]:
    subject = ctx.assets.resolve_subject(asset_id, accepts=FILE_ACCEPTS)
    url = subject.url()
    start_s = _seconds(rng.start - origin)
    duration_s = _seconds(rng.end - rng.start)
    audio_out = video_out = None
    audio_name, audio_type, _args = AUDIO_FORMATS[audio_format]
    if stage in ("both", "audio"):
        path = stage_audio_from_file(url, start_s, duration_s, work, audio_format)
        audio_out = {
            **_artifact(ctx, path, audio_name, audio_type),
            **_placed(rng.start, rng.end, origin, 1),
        }
    if stage in ("both", "video"):
        path = stage_clip_from_file(url, start_s, duration_s, work)
        video_out = {
            **_artifact(ctx, path, "clip.mp4", "video/mp4"),
            **_placed(rng.start, rng.end, origin, 1),
            "has_audio": True,
        }
    return {
        "media": "file",
        "_local": {
            "audio": str(work / audio_name) if audio_out else None,
            "video": str(work / "clip.mp4") if video_out else None,
        },
        "audio": audio_out,
        "video": video_out,
        "holes": [],
        "tracks": [],
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = inputs.data if isinstance(inputs.data, dict) else {}
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    stage = _stage(ctx)
    audio_format = _audio_format(ctx)
    align_audio = _flag((ctx.config or {}).get("alignAudioToRange"))
    rng = _range(params, ctx.config or {})
    asset_id = _subject_asset_id(ctx, params, data)

    placement = _placement_from_params(params, asset_id)
    if placement is None or rng.start < 0:
        # No placement on the trigger, or a configured / derivation range that needs
        # the asset's own fields to resolve: one core read (two for a derived asset).
        placement, rng = _placement_from_assets(ctx, asset_id, rng)
    origin = placement.origin
    # A derived asset's media is its source's.
    source_asset_id = placement.source_asset_id or ""

    _clear_stale_work()
    with tempfile.TemporaryDirectory(prefix=WORK_PREFIX) as tmp:
        work = Path(tmp)
        if placement.live:
            staged = _stage_source(
                ctx,
                source={
                    "assetId": source_asset_id or asset_id,
                    "connectorId": placement.connector_id,
                    "sourceRef": placement.source_ref,
                },
                rng=rng,
                origin=origin,
                stage=stage,
                work=work,
                audio_format=audio_format,
                align_audio=align_audio,
            )
        else:
            staged = _stage_file(
                ctx,
                asset_id=source_asset_id or asset_id,
                rng=rng,
                origin=origin,
                stage=stage,
                work=work,
                audio_format=audio_format,
            )
    staged.pop("_local", None)

    ctx.logger.info(
        "range staged",
        extra={
            "asset_id": asset_id,
            "source_asset_id": source_asset_id or None,
            "window_id": rng.window_id,
            "media": staged["media"],
            "stage": stage,
            "holes": len(staged["holes"]),
        },
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "source_asset_id": source_asset_id or None,
            "window_id": rng.window_id,
            "range": {
                "start": str(rng.start),
                "end": str(rng.end),
                "duration_seconds": _seconds(rng.end - rng.start),
            },
            "origin": str(origin),
            "slice": {
                "start_seconds": _seconds(rng.start - origin),
                "end_seconds": _seconds(rng.end - origin),
            },
            **staged,
        }
    )
