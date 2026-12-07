"""poster-frame 1.0.2 — one frame of a video becomes an asset's poster.

An asset card shows the first managed ``still/thumbnail`` location of the asset
(``assets.domain.summary_media.thumbnail_path_from_rows``, in row order). So an asset must
carry ONE poster representation for its whole life, moved forward by new versions, never
several side by side. Everything below follows from that.

1. **Which asset, which video.** ``assetId`` (default: the run's single subject, else the
   upstream output's ``asset_id``). The video is ``sourceUri`` — an ``s3://`` URI, usually a
   reference such as ``{{nodes.fetch.output.video.uri}}`` — or, when that is empty, the
   run's subject resolved by the middleware against ``consumes.accepts``. A reference the
   resolver could not fill reaches this handler as its literal ``{{...}}`` text: that means
   the upstream named no video (stage-media-range on a window with no picture), which is a
   ``no_video`` skip, not a failure.
2. **Is there anything to do.** With ``onlyIfAbsent`` (the default) any ``still/thumbnail``
   already on the asset skips the run (``present``). Without it, this node's own poster is
   refreshed — but a poster another producer registered is never duplicated, because the
   card would keep showing whichever row sorts first.
3. **The frame.** ffmpeg (the ``ffmpeg-python`` layer) decodes one frame ``offsetSeconds``
   in, clamped into the clip: past the end it takes the last frame that decodes, and failing
   that the first. A source with no picture stream is ``no_video``.
4. **Where it lives.** The JPEG is content-addressed in the managed Derived bucket —
   ``tenant/{t}/assets/{a}/representations/{rep}/sha256-{hash16}/poster.jpg`` — because
   ``/media/thumb/*`` is cached by CloudFront for a year with no query string in the cache
   key: an unchanged URL would pin the first frame. It is published the sanctioned way
   (``S3Helpers.publish_managed_bytes``: staged in this step's folder, server-side copied to
   the Derived key, tagged pending until registered), with the per-pipeline role every node
   of the pipeline runs as — no grant of its own.
5. **Its identity.** ``rep-poster-`` + 20 hex of SHA-256 over (tenant, asset): the same id on
   every run, so the catalog decides created / reaffirmed (same bytes) / superseded (a new
   frame). The component carries its SHA-256, which that decision needs.
6. **The second asset.** ``alsoAssetId`` receives the same frame whenever ``assetId``
   received a NEW one in this run (created or superseded — known before registering, from
   the asset's representations). It is registered FIRST: the primary asset's poster is what
   makes the next run skip, so writing it last means a retry after any failure redoes both
   rather than leaving the second asset without the frame.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

try:
    from node_middleware import (
        NodeContext,
        NodeContractError,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
        parse_s3_uri,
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
        node_handler,
        parse_s3_uri,
    )

from medialake_node_core.rep_identity import content_segment

#: The purpose the asset card reads (matched exactly there, so spelled exactly here).
THUMBNAIL_PURPOSE = "still/thumbnail"
POSTER_FILENAME = "poster.jpg"
JPEG_CONTENT_TYPE = "image/jpeg"
#: The algorithm label the Asset Service decides create / reaffirm / supersede on. It
#: keys on (algorithm, value), so this must be the label the catalog itself records.
CHECKSUM_ALGORITHM = "SHA256"

DEFAULT_OFFSET_SECONDS = 2.0
#: As extract-frames: indistinguishable from 2 at a fifth fewer bytes.
DEFAULT_JPEG_QUALITY = 3
MIN_JPEG_QUALITY, MAX_JPEG_QUALITY = 2, 31
#: How far before the end of the file the last-frame fallback starts decoding.
LAST_FRAME_WINDOW_SECONDS = 3.0
FFMPEG_TIMEOUT_SECONDS = 120
#: The source is downloaded whole into /tmp (4 GiB here); refuse what cannot fit.
MAX_SOURCE_BYTES = 3 * 1024 * 1024 * 1024

OUTCOME_REGISTERED = "registered"
OUTCOME_SKIPPED = "skipped"
#: The asset already has a poster (with onlyIfAbsent, any; otherwise another producer's).
REASON_PRESENT = "present"
#: The source has no picture: an audio-only file, or an upstream that staged no video.
REASON_NO_VIDEO = "no_video"
#: alsoAssetId only: assetId received no new frame in this run, so there is nothing new
#: to pass on.
REASON_UNCHANGED = "unchanged"

REGISTRATION_CREATED = "created"
REGISTRATION_REAFFIRMED = "reaffirmed"
REGISTRATION_SUPERSEDED = "superseded"

#: Separator for identity hashing — the platform-wide unit separator, which cannot occur
#: inside a tenant or asset id, so ("a", "bc") and ("ab", "c") cannot hash alike.
_SEPARATOR = "\x1f"
_REP_ID_HEX = 20

_DURATION = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")
#: A real picture stream. Cover art in an audio file is a video stream too, marked
#: "(attached pic)", and is not a frame of anything.
_VIDEO_STREAM = re.compile(r"^\s*Stream #\d+:\d+.*?: Video: ", re.MULTILINE)
_ATTACHED_PICTURE = "(attached pic)"
_NO_VIDEO_STREAM = "matches no streams"

#: JPEG start-of-frame markers (baseline, progressive, lossless, arithmetic): the segment
#: that carries the frame's height and width.
_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


# ---------------------------------------------------------------------------
# Identity and layout
# ---------------------------------------------------------------------------


def poster_representation_id(tenant_id: str, asset_id: str) -> str:
    """The asset's poster representation id — one for the asset's whole life."""
    if not tenant_id or not asset_id:
        raise NodeContractError(
            "a poster's representation id needs the tenant and the asset; got "
            f"tenant={tenant_id!r} asset={asset_id!r}"
        )
    digest = hashlib.sha256(_SEPARATOR.join((tenant_id, asset_id, "poster")).encode()).hexdigest()
    return f"rep-poster-{digest[:_REP_ID_HEX]}"


def poster_key(tenant_id: str, asset_id: str, representation_id: str, sha256_hex: str) -> str:
    """Tenant-first, content-addressed managed key for one render of an asset's poster."""
    segment = content_segment(sha256_hex, algorithm="sha256")
    return (
        f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}"
        f"/{segment}/{POSTER_FILENAME}"
    )


def jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """``(width, height)`` from a JPEG's start-of-frame segment.

    Raises:
        ValueError: The bytes are not a JPEG, or carry no frame header.
    """
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG (no start-of-image marker)")
    index = 2
    while index + 4 <= len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker == 0xFF:  # fill byte
            index += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:  # stand-alone markers
            index += 2
            continue
        if marker in (0xD9, 0xDA):  # end of image / start of scan before any frame header
            break
        length = int.from_bytes(data[index + 2 : index + 4], "big")
        if marker in _SOF_MARKERS and index + 9 <= len(data):
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return width, height
        index += 2 + length
    raise ValueError("JPEG has no frame header")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else str(value).strip()


def _unresolved(value: str) -> bool:
    """A ``{{...}}`` the middleware could not fill reaches the handler as literal text."""
    return "{{" in value


def _flag(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


def _offset(value: Any) -> float:
    if value is None or value == "":
        return DEFAULT_OFFSET_SECONDS
    try:
        offset = float(value)
    except (TypeError, ValueError):
        raise NodeContractError(f"offsetSeconds must be a number, got {value!r}") from None
    return max(0.0, offset)


def _quality(value: Any) -> int:
    try:
        quality = int(value) if value not in (None, "") else DEFAULT_JPEG_QUALITY
    except (TypeError, ValueError):
        quality = DEFAULT_JPEG_QUALITY
    return min(MAX_JPEG_QUALITY, max(MIN_JPEG_QUALITY, quality))


def _target_asset(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]) -> str:
    """``assetId``, else the run's single subject, else the upstream output's asset id."""
    configured = _text(config.get("assetId"))
    if configured:
        if _unresolved(configured):
            raise NodeContractError(
                f"assetId {configured!r} did not resolve, so there is no asset to give the "
                "poster to; reference a field the upstream node returns"
            )
        return configured
    subjects = [str(a) for a in (ctx.subject_asset_ids or []) if a]
    if len(subjects) == 1:
        return subjects[0]
    upstream = _text(data.get("asset_id") or data.get("assetId"))
    if upstream and not _unresolved(upstream):
        return upstream
    raise NodeContractError(
        "no asset to give the poster to: set assetId, run the pipeline on one subject "
        "asset, or follow a node whose output names asset_id"
    )


def _also_asset(config: dict[str, Any], asset_id: str, log: Any) -> str | None:
    value = _text(config.get("alsoAssetId"))
    if not value or value == asset_id:
        return None
    if _unresolved(value):
        log.info(
            "poster-frame: alsoAssetId did not resolve; no second asset",
            extra={"also_asset_reference": value},
        )
        return None
    return value


@dataclass(frozen=True)
class Source:
    """Where the video is, and — when it is the run's subject — what was read."""

    uri: str
    representation_id: str | None = None
    asset_id: str | None = None


#: The configured ``sourceUri`` was a reference the resolver left unfilled.
_NO_UPSTREAM_VIDEO = "upstream-named-no-video"
#: ``sourceUri`` is empty: the video is the run's subject.
_FROM_SUBJECT = "subject"


def _source_spec(config: dict[str, Any]) -> str:
    """The configured ``sourceUri``, validated without touching anything.

    Returns the URI, :data:`_NO_UPSTREAM_VIDEO` or :data:`_FROM_SUBJECT`.
    """
    configured = _text(config.get("sourceUri"))
    if not configured:
        return _FROM_SUBJECT
    if _unresolved(configured):
        return _NO_UPSTREAM_VIDEO
    if not configured.startswith("s3://"):
        raise NodeContractError(f"sourceUri must be an s3:// URI, got {configured!r}")
    return configured


def _subject_source(ctx: NodeContext) -> Source:
    """The run's subject, as the middleware resolved it against ``consumes.accepts``."""
    subject = ctx.subject
    if subject is None:
        raise NodeContractError(
            "no source video: set sourceUri, or run on a subject asset that has a viewing "
            "proxy (proxy/viewing) or an original (source/original)"
        )
    try:
        uri = subject.primary().uri
    except Exception as exc:  # noqa: BLE001 — no entry-point component, typed by the accessor
        raise NodeContractError(
            f"the subject {subject.asset_id!r} has no single file to take a frame from: {exc}"
        ) from None
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        raise NodeContractError(
            f"the subject {subject.asset_id!r} resolved to {uri!r}, which is not an s3:// "
            "object; set sourceUri to a video in S3"
        )
    return Source(uri=uri, representation_id=subject.representation_id, asset_id=subject.asset_id)


# ---------------------------------------------------------------------------
# The asset's posters
# ---------------------------------------------------------------------------


def _rep_id(rep: dict[str, Any]) -> str:
    return str(rep.get("representationId") or rep.get("representation_id") or "")


def _posters(ctx: NodeContext, asset_id: str) -> list[dict[str, Any]]:
    """The asset's ``still/thumbnail`` representations (wire shape)."""
    return [
        rep
        for rep in ctx.assets.list_representations(asset_id)
        if THUMBNAIL_PURPOSE in (rep.get("purposes") or [])
    ]


def _content_hash(rep: dict[str, Any]) -> str | None:
    """The single component's content hash, or ``None`` when it cannot be compared."""
    hashes = [
        component.get("contentHash") or component.get("content_hash")
        for component in rep.get("components") or []
        if isinstance(component, dict)
    ]
    return hashes[0] if len(hashes) == 1 and hashes[0] else None


# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------


def _ffmpeg_exe() -> str:
    import imageio_ffmpeg  # noqa: PLC0415 — provided by the ffmpeg-python layer

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run(args: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(  # noqa: S603 — fixed argv, no shell
            args,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise NodeTransientError("ffmpeg did not finish within its budget") from None


def _line_at(text: str, start: int) -> str:
    end = text.find("\n", start)
    return text[start:] if end < 0 else text[start:end]


@dataclass(frozen=True)
class Probe:
    """What ffmpeg's input banner says about the source."""

    has_picture: bool
    duration_seconds: float | None


def probe(ffmpeg: str, path: Path) -> Probe:
    """Read the source's streams and duration from ffmpeg's input banner.

    Raises:
        NodePermanentError: ffmpeg cannot read the file as media at all.
    """
    banner = _run([ffmpeg, "-hide_banner", "-nostdin", "-i", str(path)]).stderr or ""
    if "Input #0" not in banner:
        tail = " | ".join(banner.strip().splitlines()[-3:])
        raise NodePermanentError(f"ffmpeg cannot read the source as media: {tail}")
    has_picture = any(
        _ATTACHED_PICTURE not in _line_at(banner, match.start())
        for match in _VIDEO_STREAM.finditer(banner)
    )
    found = _DURATION.search(banner)
    duration = None
    if found:
        hours, minutes, seconds = found.groups()
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return Probe(has_picture=has_picture, duration_seconds=duration)


@dataclass(frozen=True)
class Frame:
    data: bytes
    width: int
    height: int
    offset_seconds: float

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def extract_frame(
    ffmpeg: str,
    source: Path,
    work: Path,
    *,
    offset_seconds: float,
    duration_seconds: float | None,
    jpeg_quality: int = DEFAULT_JPEG_QUALITY,
) -> Frame | None:
    """One JPEG frame ``offset_seconds`` into the video, clamped into the clip.

    Tried in order: the frame at the offset (when the offset is inside the clip, or the
    clip's length is unknown); the last frame that decodes in the clip's final seconds;
    the first frame. ``-ss`` before ``-i`` seeks to the keyframe before the offset and
    decodes only from there. ``0:V:0`` is the first video stream that is a picture, not
    cover art.

    Returns ``None`` when the source has no picture stream after all.

    Raises:
        NodePermanentError: Nothing decodes from a source that has a picture stream.
    """
    attempts: list[tuple[float, list[str]]] = []
    if duration_seconds is None or offset_seconds < duration_seconds:
        attempts.append(
            (
                offset_seconds,
                ["-ss", f"{offset_seconds:.3f}", "-i", str(source), "-frames:v", "1"],
            )
        )
    if duration_seconds is not None and duration_seconds > 0:
        window = min(LAST_FRAME_WINDOW_SECONDS, duration_seconds)
        # Every frame of the clip's last seconds is written over the same file, so the
        # survivor is the last frame that decodes.
        attempts.append((duration_seconds, ["-sseof", f"-{window:.3f}", "-i", str(source)]))
    attempts.append((0.0, ["-i", str(source), "-frames:v", "1"]))

    errors: list[str] = []
    for index, (position, args) in enumerate(attempts):
        out = work / f"frame-{index}.jpg"
        result = _run(
            [
                ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                *args,
                "-map", "0:V:0", "-an", "-sn", "-dn",
                "-q:v", str(jpeg_quality),
                "-update", "1", "-f", "image2", str(out),
            ]
        )  # fmt: skip
        stderr = (result.stderr or "").strip()
        if _NO_VIDEO_STREAM in stderr:
            return None
        if out.is_file() and out.stat().st_size > 0:
            data = out.read_bytes()
            try:
                width, height = jpeg_dimensions(data)
            except ValueError as exc:
                errors.append(f"{position:.3f}s: {exc}")
                continue
            return Frame(data=data, width=width, height=height, offset_seconds=position)
        errors.append(f"{position:.3f}s: {stderr.splitlines()[-1] if stderr else 'no frame'}")
    raise NodePermanentError("ffmpeg decoded no frame from the source: " + " | ".join(errors))


# ---------------------------------------------------------------------------
# Reading the source, publishing, registering
# ---------------------------------------------------------------------------


def _download(ctx: NodeContext, uri: str, dest: Path) -> None:
    bucket, key = parse_s3_uri(uri)
    client = ctx.s3.client
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = str((exc.response.get("Error") or {}).get("Code") or "")
        if code in ("404", "NoSuchKey", "NotFound"):
            raise NodePermanentError(f"the source video {uri} does not exist") from None
        raise
    size = int(head.get("ContentLength") or 0)
    if size > MAX_SOURCE_BYTES:
        raise NodePermanentError(
            f"the source video is {size} bytes; poster-frame reads at most {MAX_SOURCE_BYTES} "
            "(point sourceUri at a proxy rather than an original)"
        )
    client.download_file(bucket, key, str(dest))


class _Publisher:
    """Stage the JPEG once in this step's folder, then copy it to each managed key."""

    def __init__(self, ctx: NodeContext, frame: Frame, derived_bucket: str) -> None:
        self._ctx = ctx
        self._frame = frame
        self._bucket = derived_bucket
        self._staged: str | None = None

    def publish(self, key: str) -> str:
        destination = f"s3://{self._bucket}/{key}"
        s3 = self._ctx.s3
        if self._staged is None:
            s3.publish_managed_bytes(
                instance_id=self._ctx.instance_id,
                name=POSTER_FILENAME,
                body=self._frame.data,
                content_type=JPEG_CONTENT_TYPE,
                destination_uri=destination,
            )
            self._staged = s3.node_artifact_uri(self._ctx.instance_id, POSTER_FILENAME)
        else:
            s3.copy_to_managed(
                staged_uri=self._staged,
                destination_uri=destination,
                content_type=JPEG_CONTENT_TYPE,
            )
        return destination


def _registration(result: dict[str, Any]) -> str:
    if result.get("superseded_from") is not None:
        return REGISTRATION_SUPERSEDED
    if result.get("created") is False:
        return REGISTRATION_REAFFIRMED
    return REGISTRATION_CREATED


def _derived_from(source: Source, asset_id: str) -> dict[str, Any] | None:
    """Lineage: the subject representation the frame came from, when it came from one."""
    if not source.representation_id:
        return None
    pointer: dict[str, Any] = {"representation_id": source.representation_id}
    if source.asset_id and source.asset_id != asset_id:
        pointer["asset_id"] = source.asset_id
    return pointer


def _register(
    ctx: NodeContext,
    asset_id: str,
    representation_id: str,
    uri: str,
    frame: Frame,
    source: Source,
) -> dict[str, Any]:
    component = {
        "kind": "image",
        "format": "jpeg",
        "role": "primary",
        "contentHash": frame.sha256,
        "checksumAlgorithm": CHECKSUM_ALGORITHM,
        "sizeBytes": len(frame.data),
        # Root and key (``managed:derived``), the only Location shape the asset
        # service accepts; it derives the bucket, the URI and the managed origin.
        "locations": [ctx.assets.location(uri)],
    }
    return ctx.assets.register_representation(
        asset_id,
        purposes=[THUMBNAIL_PURPOSE],
        structure="single_file",
        technical={
            "media_type": "image",
            "format": "jpeg",
            "width": frame.width,
            "height": frame.height,
        },
        derived_from=_derived_from(source, asset_id),
        components=[component],
        representation_id=representation_id,
        size_bytes=len(frame.data),
    )


def _also_skipped(also_id: str | None, reason: str) -> dict[str, Any] | None:
    if also_id is None:
        return None
    return {
        "asset_id": also_id,
        "outcome": OUTCOME_SKIPPED,
        "reason": reason,
        "representation_id": None,
    }


def _give_also(
    ctx: NodeContext,
    also_id: str,
    frame: Frame,
    publisher: _Publisher,
    source: Source,
    log: Any,
) -> dict[str, Any]:
    """The second asset gets the frame — unless another producer's poster is on it."""
    representation_id = poster_representation_id(ctx.tenant_id, also_id)
    foreign = [p for p in _posters(ctx, also_id) if _rep_id(p) != representation_id]
    if foreign:
        log.info(
            "poster-frame: the second asset carries another producer's poster; left alone",
            extra={"also_asset_id": also_id, "existing_representation_id": _rep_id(foreign[0])},
        )
        return {
            "asset_id": also_id,
            "outcome": OUTCOME_SKIPPED,
            "reason": REASON_PRESENT,
            "representation_id": None,
        }
    uri = publisher.publish(poster_key(ctx.tenant_id, also_id, representation_id, frame.sha256))
    result = _register(ctx, also_id, representation_id, uri, frame, source)
    log.info(
        "poster-frame: poster given to the second asset",
        extra={
            "also_asset_id": also_id,
            "representation_id": result.get("representation_id"),
            "registration": _registration(result),
            "version": result.get("version"),
        },
    )
    return {
        "asset_id": also_id,
        "outcome": OUTCOME_REGISTERED,
        "reason": None,
        "representation_id": result.get("representation_id"),
    }


def _skipped(asset_id: str, reason: str, also_id: str | None) -> NodeOutput:
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "outcome": OUTCOME_SKIPPED,
            "reason": reason,
            "poster": None,
            "also": _also_skipped(also_id, REASON_UNCHANGED),
        }
    )


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    # Everything that needs no I/O first, so a misconfigured node (an unresolvable assetId,
    # a sourceUri that is not s3://) fails on every asset, not only on those without a
    # poster.
    asset_id = _target_asset(ctx, config, data)
    also_id = _also_asset(config, asset_id, log)
    spec = _source_spec(config)
    only_if_absent = _flag(config.get("onlyIfAbsent"), True)
    offset = _offset(config.get("offsetSeconds"))
    quality = _quality(config.get("jpegQuality"))
    representation_id = poster_representation_id(ctx.tenant_id, asset_id)

    posters = _posters(ctx, asset_id)
    own = next((p for p in posters if _rep_id(p) == representation_id), None)
    foreign = [p for p in posters if _rep_id(p) != representation_id]
    if (posters and only_if_absent) or foreign:
        log.info(
            "poster-frame: the asset already has a poster",
            extra={
                "asset_id": asset_id,
                "existing_representation_id": _rep_id((foreign or posters)[0]),
                "only_if_absent": only_if_absent,
            },
        )
        return _skipped(asset_id, REASON_PRESENT, also_id)
    if spec == _NO_UPSTREAM_VIDEO:
        log.info(
            "poster-frame: the upstream named no video",
            extra={"asset_id": asset_id, "source_reference": _text(config.get("sourceUri"))},
        )
        return _skipped(asset_id, REASON_NO_VIDEO, also_id)
    source = _subject_source(ctx) if spec == _FROM_SUBJECT else Source(uri=spec)

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise NodePermanentError(
            "no managed Derived bucket is configured (ctx.derived_bucket / DERIVED_BUCKET)"
        )

    ffmpeg = _ffmpeg_exe()
    with tempfile.TemporaryDirectory(prefix="poster-frame-") as scratch:
        work = Path(scratch)
        local = work / "source"
        _download(ctx, source.uri, local)
        probed = probe(ffmpeg, local)
        frame = (
            extract_frame(
                ffmpeg,
                local,
                work,
                offset_seconds=offset,
                duration_seconds=probed.duration_seconds,
                jpeg_quality=quality,
            )
            if probed.has_picture
            else None
        )
    if frame is None:
        log.info(
            "poster-frame: the source has no picture",
            extra={"asset_id": asset_id, "source_uri": source.uri},
        )
        return _skipped(asset_id, REASON_NO_VIDEO, also_id)

    # Known before registering: the asset receives a NEW frame unless its own poster
    # already holds exactly these bytes (which the catalog would only reaffirm).
    fresh = own is None or _content_hash(own) != frame.sha256
    publisher = _Publisher(ctx, frame, derived_bucket)
    also = None
    if also_id is not None:
        also = (
            _give_also(ctx, also_id, frame, publisher, source, log)
            if fresh
            else _also_skipped(also_id, REASON_UNCHANGED)
        )

    uri = publisher.publish(poster_key(ctx.tenant_id, asset_id, representation_id, frame.sha256))
    result = _register(ctx, asset_id, representation_id, uri, frame, source)
    registration = _registration(result)
    log.info(
        "poster-frame: poster registered",
        extra={
            "asset_id": asset_id,
            "representation_id": result.get("representation_id"),
            "registration": registration,
            "version": result.get("version"),
            "poster_uri": uri,
            "offset_seconds": frame.offset_seconds,
            "width": frame.width,
            "height": frame.height,
        },
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "outcome": OUTCOME_REGISTERED,
            "reason": None,
            "poster": {
                "uri": uri,
                "width": frame.width,
                "height": frame.height,
                "sha256": frame.sha256,
                "representation_id": result.get("representation_id") or representation_id,
                "offset_seconds": round(frame.offset_seconds, 3),
                "version": result.get("version"),
                "version_id": result.get("version_id"),
                "registration": registration,
            },
            "also": also,
        }
    )
