"""streaming-transcode 1.0.0: encode a video while its multipart upload is still arriving.

Runs as an ECS Fargate task (``execution_pattern: ecs_fargate``) for the life of the
upload. Started from ``ObjectIngestStarted`` with ``decodable_from_start`` true, it:

1. Spools the upload's parts with S3 GetPart into the contiguous prefix of
   the object on local disk (``spool.UploadSpool``), parts out of order held aside.
2. Serves that prefix to ONE ffmpeg over loopback HTTP; reads past the bytes received
   block until they arrive (``spool.SpoolServer``).
3. Encodes once, through the ``tee`` muxer, into
   - MP4 analysis clips of ``clip_seconds`` (default 30) with their source time ranges,
     each stored as soon as it closes and announced as a fan-out item
     (``media-lake.fanout`` / ``FanOutItem``, topic ``clip_topic``) so a pipeline can
     embed it while the upload continues, and
   - a growing fragmented MP4 of the whole source (``encode``).
4. When the upload completes, proves the bytes it encoded are the completed object's
   (composite multipart ETag, ``UploadSpool.verify``). On a mismatch (a part re-uploaded
   or left out) it discards that pass and encodes again from the completed object.
5. Remuxes the full file to a conventional ``faststart`` MP4 and publishes it to the
   managed (Derived) plane as the viewing proxy, in the shape representation-register
   reads.

An aborted upload fails the step. A source already complete when the step starts (no
upload in progress) is encoded from the object, so the node also works on a re-run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from encode import EncodeSettings, aligned_clip_seconds, closed_clips, remux_to_mp4
from encode import start as start_encode
from medialake_node_core.locations import derived_location
from mp4info import read_durations
from node_middleware import NodeContext, NodeInput, NodeOutput, NodePermanentError, node_handler
from spool import SpoolServer, UploadSpool
from stems import StemCutter

logger = logging.getLogger(__name__)

#: The fan-out item contract (``shared_utilities.fan_out_events``). Copied rather than
#: imported because this image does not ship the shared-utilities layer; a test pins the
#: copies to the originals.
FANOUT_SOURCE = "media-lake.fanout"
FANOUT_DETAIL_TYPE = "FanOutItem"
DEFAULT_CLIP_TOPIC = "streaming-clips"
DEFAULT_TRANSCRIPT_TOPIC = "streaming-transcript-chunks"
_PUBLISH_ATTEMPTS = 4
DEFAULT_SPOOL_LIMIT_GB = 150


@dataclass(frozen=True)
class TranscriptSettings:
    """Padded audio stems for a transcript made while the upload arrives."""

    enabled: bool = True
    chunk_seconds: int = 15
    padding_seconds: float = 2.0
    topic: str = DEFAULT_TRANSCRIPT_TOPIC


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_RE = re.compile(r"Video:.*?(\d{2,5})x(\d{2,5})")
#: The sample rates MediaConvert's AAC output accepts.
_AAC_SAMPLE_RATES = {8000, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000}
#: Below this, a longer audio track is AAC priming or rounding, not missing video.
_PAD_THRESHOLD_SECONDS = 0.1


def _ffmpeg() -> str:
    import imageio_ffmpeg  # noqa: PLC0415 - bundled static binary, resolved lazily

    return imageio_ffmpeg.get_ffmpeg_exe()


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://") or "/" not in uri[5:]:
        raise NodePermanentError(f"source is not an s3:// URI: {uri!r}")
    bucket, key = uri[5:].split("/", 1)
    return bucket, key


def _settings(config: dict[str, Any]) -> EncodeSettings:
    def _int(name: str, default: int, lo: int, hi: int) -> int:
        try:
            value = int(config.get(name, default))
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    def _bool(name: str, default: bool) -> bool:
        value = config.get(name, default)
        if isinstance(value, str):
            return value.strip().lower() not in ("false", "0", "no", "off", "")
        return bool(value)

    rate = _int("audio_sample_rate", 48000, 8000, 96000)
    segment = _int("segment_seconds", 6, 1, 10)
    clip = aligned_clip_seconds(_int("clip_seconds", 30, 1, 600), segment)
    if clip > 600:
        clip -= segment
    return EncodeSettings(
        clip_seconds=clip,
        max_height=_int("max_height", 1080, 144, 2160),
        crf=_int("crf", 20, 16, 35),
        preset=str(config.get("preset") or "veryfast"),
        max_bitrate_kbps=_int("max_bitrate_kbps", 8000, 500, 100000),
        audio_bitrate_kbps=_int("audio_bitrate_kbps", 128, 32, 320),
        audio_sample_rate=rate if rate in _AAC_SAMPLE_RATES else 48000,
        pad_video=_bool("pad_video", True),
        segment_seconds=segment,
    )


def _transcript_settings(config: dict[str, Any]) -> TranscriptSettings:
    def _num(name: str, default: float, lo: float, hi: float) -> float:
        try:
            value = float(config.get(name, default))
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    enabled = config.get("transcript_stems", True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in ("false", "0", "no", "off", "")
    return TranscriptSettings(
        enabled=bool(enabled),
        chunk_seconds=int(_num("transcript_chunk_seconds", 15, 5, 120)),
        padding_seconds=_num("transcript_padding_seconds", 2.0, 0.0, 5.0),
        topic=str(config.get("transcript_topic") or DEFAULT_TRANSCRIPT_TOPIC).strip()
        or DEFAULT_TRANSCRIPT_TOPIC,
    )


def _probe(path: Path) -> dict[str, Any]:
    """Duration and frame size of an MP4 from ffmpeg's banner (the image has no ffprobe)."""
    proc = subprocess.run(  # noqa: S603
        [_ffmpeg(), "-hide_banner", "-nostdin", "-i", str(path)],
        capture_output=True,
        text=True,
    )
    out: dict[str, Any] = {}
    match = _DURATION_RE.search(proc.stderr)
    if match:
        h, m, s = match.groups()
        out["duration_seconds"] = round(int(h) * 3600 + int(m) * 60 + float(s), 3)
    video = _VIDEO_RE.search(proc.stderr)
    if video:
        out["width"], out["height"] = int(video.group(1)), int(video.group(2))
    return out


class _ClipPublisher:
    """Store each closed clip under this step's artifacts and announce it."""

    def __init__(
        self,
        ctx: NodeContext,
        asset_id: str,
        upload_id: str | None,
        attempt: int,
        *,
        segment_seconds: int = 6,
        topic: str = DEFAULT_CLIP_TOPIC,
    ):
        self.ctx, self.asset_id, self.upload_id, self.attempt = ctx, asset_id, upload_id, attempt
        self.segment_seconds, self.topic = segment_seconds, topic
        self.published: list[dict[str, Any]] = []
        self._events = None
        self._events_v2 = None

    def _bus(self) -> Any:
        if self._events is None:
            import boto3  # noqa: PLC0415

            self._events = boto3.client("events")
        return self._events

    def _bus_v2(self) -> Any:
        if self._events_v2 is None:
            import boto3  # noqa: PLC0415

            self._events_v2 = boto3.client("eventbridgev2")
        return self._events_v2

    def publish_new(self, workdir: Path) -> None:
        for clip in closed_clips(workdir)[len(self.published) :]:
            uri = self.ctx.s3.node_artifact_uri(
                self.ctx.instance_id, f"clips/{self.attempt}/{clip.path.name}"
            )
            bucket, key = _parse_s3_uri(uri)
            self.ctx.s3.client.upload_file(
                str(clip.path), bucket, key, ExtraArgs={"ContentType": "video/mp4"}
            )
            start, end = round(clip.start_seconds, 3), round(clip.end_seconds, 3)
            record = {
                "index": clip.index,
                "start_seconds": start,
                "end_seconds": end,
                # Milliseconds too, so a consumer can pass the offset straight through
                # without arithmetic (template expressions have none).
                "start_ms": int(round(start * 1000)),
                "end_ms": int(round(end * 1000)),
                "segment_seconds": self.segment_seconds,
                "uri": uri,
                "attempt": self.attempt,
            }
            record["announced"] = self._announce(record)
            self.published.append(record)
            clip.path.unlink(missing_ok=True)

    def fan_out_detail(self, record: dict[str, Any]) -> dict[str, Any]:
        """A ``media-lake.fanout`` / ``FanOutItem`` detail, the shape Publish Event per
        Item sends, so a pipeline subscribes with a Service Event Trigger on Fan-out
        Items narrowed to the topic, and reads the clip as ``params.item``.

        ``fan_out_item_id`` names the run: one per (execution, attempt, clip), so a
        retried publish starts nothing twice while a re-encode (attempt 2, the bytes of
        attempt 1 were not the object's) embeds its clips again.
        """
        group = self._group()
        item = {
            "asset_id": self.asset_id,
            "upload_id": self.upload_id or "",
            **{k: v for k, v in record.items() if k != "announced"},
        }
        return {
            "item": item,
            "tenant_id": self.ctx.tenant_id,
            "asset_id": self.asset_id,
            "topic": self.topic,
            "fan_out_group_id": group,
            "fan_out_item_id": f"{group}:{record['index']}",
            "fan_out_index": record["index"],
            # The total is not known until the upload ends; Fan-out Item consumers do
            # not need it, and fan_out_params drops an absent key.
            "execution_id": self.ctx.execution_id,
            "created_by_run_id": getattr(self.ctx, "node_run_id", "") or "",
            "pipeline_id": self.ctx.pipeline_id,
            "event_id": f"{group}:{record['index']}",
            "correlation_id": getattr(self.ctx, "correlation_id", "") or "",
        }

    def _group(self) -> str:
        return f"fo_{self.ctx.execution_id}:{self.ctx.instance_id}:{self.attempt}"

    def _announce(self, record: dict[str, Any]) -> bool:
        """Publish the clip's fan-out item. True when EventBridge accepted it.

        A failure does not fail the step: the clip is stored and listed in the output,
        and the proxy, which the run exists to make, is unaffected. It is logged as an
        error and the record says ``announced: false``.
        """
        bus_arn = _v2_bus_arn()
        bus = os.environ.get("EVENT_BUS_NAME", "")
        log = self.ctx.logger or logger
        if not bus and not bus_arn:
            log.warning(
                "EVENT_BUS_NAME not set; clip not announced", extra={"clip": record["index"]}
            )
            return False
        detail = self.fan_out_detail(record)
        entry = {
            "Source": FANOUT_SOURCE,
            "DetailType": FANOUT_DETAIL_TYPE,
            "Detail": json.dumps(detail, default=str),
        }
        if not bus_arn:
            entry["EventBusName"] = bus
        else:
            entry["SystemMetadata"] = _v2_metadata(detail)
        error = ""
        for attempt in range(_PUBLISH_ATTEMPTS):
            try:
                if bus_arn:
                    response = self._bus_v2().put_events(EventBusArn=bus_arn, Entries=[entry])
                else:
                    response = self._bus().put_events(Entries=[entry])
                result = (response.get("Entries") or [{}])[0]
                code = result.get("ErrorCode")
                # put_events reports a refused entry in the response, not by raising.
                # On EventsV2 a suppressed duplicate (a retried publish) is a success.
                if bus_arn and (not code or code == "DEDUPLICATED"):
                    return True
                if not bus_arn and not response.get("FailedEntryCount") and not code:
                    return True
                error = f"{code}: {result.get('ErrorMessage')}"
            except Exception as exc:  # noqa: BLE001 - retried, then reported below
                error = str(exc)
            if attempt + 1 < _PUBLISH_ATTEMPTS:
                time.sleep(0.5 * (2**attempt))
        log.error(
            "STREAMING_TRANSCODE_CLIP_NOT_ANNOUNCED",
            extra={"clip": record["index"], "error": error},
        )
        return False


def _v2_bus_arn() -> str:
    """The EventsV2 bus from ``EVENT_BUS_ARN``, or ``""`` (classic)."""
    arn = os.environ.get("EVENT_BUS_ARN", "")
    return arn if ":event-busv2/" in arn else ""


def _v2_metadata(detail: dict[str, Any]) -> dict[str, str]:
    """``EventGroupId`` / ``DeduplicationId`` for one fan-out item, as fan-out-events
    sets them: grouped per fan-out group, deduplicated on the item id, so a retried
    publish of the same clip or stem is suppressed by the bus."""
    tenant = str(detail.get("tenant_id") or "_")
    group = f"{tenant}:fan_out_group:{detail.get('fan_out_group_id', '')}"
    if len(group) > 128:
        digest = hashlib.sha256(group.encode()).hexdigest()[:40]
        group = f"{tenant[:64]}:fan_out_group:h:{digest}"[:128]
    unit = f"{FANOUT_SOURCE}|{FANOUT_DETAIL_TYPE}|{detail.get('fan_out_item_id', '')}"
    return {"EventGroupId": group, "DeduplicationId": hashlib.sha256(unit.encode()).hexdigest()}


class _StemPublisher(_ClipPublisher):
    """Store each transcript stem (a chunk's padded audio) and announce it.

    Same fan-out contract as the clips, on its own topic and fan-out group, so a
    transcript pipeline runs once per chunk. The item says where the stem's first
    sample sits on the source timeline (``offset_ms``) and which slice of the timeline
    its transcript is published as (``slice_start_ms`` / ``slice_end_ms``); the consumer
    keeps the cues that start inside the slice. ``final`` marks the last chunk.
    """

    def __init__(
        self,
        ctx: NodeContext,
        asset_id: str,
        upload_id: str | None,
        attempt: int,
        *,
        cutter: StemCutter,
        topic: str,
    ):
        super().__init__(ctx, asset_id, upload_id, attempt, topic=topic)
        self.cutter = cutter
        self.failed = ""

    def _group(self) -> str:
        return f"fo_{self.ctx.execution_id}:{self.ctx.instance_id}:transcript:{self.attempt}"

    def publish_new(self, workdir: Path, *, final: bool = False) -> None:  # noqa: ARG002
        for stem in self.cutter.ready(final=final):
            uri = self.ctx.s3.node_artifact_uri(
                self.ctx.instance_id, f"transcript/{self.attempt}/{stem.path.name}"
            )
            bucket, key = _parse_s3_uri(uri)
            self.ctx.s3.client.upload_file(
                str(stem.path), bucket, key, ExtraArgs={"ContentType": "audio/mp4"}
            )
            record = {
                "index": stem.index,
                "audio_uri": uri,
                "offset_ms": stem.offset_ms,
                "slice_start_ms": stem.slice_start_ms,
                "slice_end_ms": stem.slice_end_ms,
                "final": stem.final,
                "attempt": self.attempt,
            }
            record["announced"] = self._announce(record)
            self.published.append(record)
            stem.path.unlink(missing_ok=True)


def _encode_pass(
    ctx: NodeContext,
    *,
    bucket: str,
    key: str,
    upload_id: str | None,
    asset_id: str,
    settings: EncodeSettings,
    workdir: Path,
    attempt: int,
    spool_limit: int,
    topic: str = DEFAULT_CLIP_TOPIC,
    transcript: TranscriptSettings | None = None,
) -> tuple[UploadSpool, _ClipPublisher, _StemPublisher | None, float, float]:
    """One spool + encode run. Returns the spool, the clips published, the transcript
    stems published (``None`` when off), the encoder's finish time, and the seconds of
    black video added at the end."""
    log = ctx.logger or logger
    s3 = ctx.s3.client
    spool = UploadSpool(
        s3, bucket, key, upload_id or "", workdir, poll_seconds=2.0, max_bytes=spool_limit
    )
    if upload_id:
        spool.start()
    else:
        spool._finish()  # noqa: SLF001 - object mode: read the completed object's parts
    pad_seconds = _pad_seconds(spool, settings, log)
    clips = _ClipPublisher(
        ctx, asset_id, upload_id, attempt, segment_seconds=settings.segment_seconds, topic=topic
    )
    stems = None
    if transcript is not None and transcript.enabled:
        cutter = StemCutter(
            workdir,
            chunk_seconds=transcript.chunk_seconds,
            lead_seconds=transcript.padding_seconds,
            tail_seconds=transcript.padding_seconds,
            rate=settings.audio_sample_rate,
            ffmpeg=_ffmpeg(),
        )
        stems = _StemPublisher(
            ctx, asset_id, upload_id, attempt, cutter=cutter, topic=transcript.topic
        )
    with SpoolServer(spool) as url:
        proc = start_encode(_ffmpeg(), url, workdir, settings, pad_seconds)
        while proc.poll() is None:
            clips.publish_new(workdir)
            stems = _publish_stems(stems, workdir, log)
            if spool.error is not None:
                proc.kill()
                break
            time.sleep(1.0)
    spool.join(60)
    if spool.error is not None:
        raise NodePermanentError(f"reading the upload failed: {spool.error}") from spool.error
    if spool.state.aborted:
        raise NodePermanentError(
            f"upload {upload_id} of s3://{bucket}/{key} was aborted; there is no object to encode"
        )
    if proc.returncode != 0:
        tail = (workdir / "ffmpeg.log").read_text(errors="replace")[-1500:]
        raise NodePermanentError(f"ffmpeg exited {proc.returncode}: {tail}")
    clips.publish_new(workdir)
    stems = _publish_stems(stems, workdir, log, final=True)
    log.info(
        "STREAMING_TRANSCODE_PASS_DONE",
        extra={
            "attempt": attempt,
            "clips": len(clips.published),
            "stems": len(stems.published) if stems else 0,
            "upload_id": upload_id,
        },
    )
    return spool, clips, stems, time.time(), pad_seconds


def _publish_stems(
    stems: _StemPublisher | None, workdir: Path, log: Any, *, final: bool = False
) -> _StemPublisher | None:
    """Cut and announce the stems that are ready. A failure stops the transcript stems
    for this pass and is logged; it never fails the encode, whose proxy is the run's
    product. A source with no audio writes no ADTS and so no stems."""
    if stems is None or stems.failed:
        return stems
    try:
        stems.publish_new(workdir, final=final)
    except Exception as exc:  # noqa: BLE001 - reported, then the stems stop
        stems.failed = str(exc)
        log.error("STREAMING_TRANSCODE_STEMS_FAILED", extra={"error": str(exc)})
    return stems


def _pad_seconds(spool: UploadSpool, settings: EncodeSettings, log: Any) -> float:
    """Black video to add so the video lasts as long as the audio (MediaConvert PadVideo).

    Read from the index at the front of the source, before the encode starts. An index
    that cannot be read (not at the front, fragmented) pads nothing; the encode itself
    does not depend on it.
    """
    if not settings.pad_video:
        return 0.0
    try:
        durations = read_durations(spool.read)
    except Exception as exc:  # noqa: BLE001 - padding is best effort; the encode is not
        log.warning("track durations unreadable; not padding", extra={"error": str(exc)})
        return 0.0
    shortfall = durations.video_shortfall()
    pad = round(shortfall, 3) if shortfall > _PAD_THRESHOLD_SECONDS else 0.0
    log.info(
        "STREAMING_TRANSCODE_TRACKS",
        extra={
            "video_seconds": durations.video_seconds,
            "audio_seconds": durations.audio_seconds,
            "pad_seconds": pad,
        },
    )
    return pad


def _upload_in_progress(ctx: NodeContext) -> tuple[str, str | None]:
    """The source URI, and the upload id when its location is still receiving."""
    subject = getattr(ctx, "subject", None)
    if subject is None:
        raise NodePermanentError("streaming-transcode needs the run's subject asset")
    primary = subject.primary()
    if not primary.uri:
        raise NodePermanentError(f"subject {subject.asset_id} has no source location")
    receiving = primary.storage_status == "receiving"
    return primary.uri, (primary.upload_id if receiving else None)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    config = dict(ctx.config or {})
    log = ctx.logger or logger
    settings = _settings(config)
    asset_id = str(getattr(ctx.subject, "asset_id", "") or "")
    source_uri, upload_id = _upload_in_progress(ctx)
    bucket, key = _parse_s3_uri(source_uri)
    spool_limit = int(float(config.get("spool_limit_gb") or DEFAULT_SPOOL_LIMIT_GB) * 1024**3)
    topic = str(config.get("clip_topic") or DEFAULT_CLIP_TOPIC).strip() or DEFAULT_CLIP_TOPIC
    transcript = _transcript_settings(config)
    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise NodePermanentError("DERIVED_BUCKET not configured")
    started = time.time()

    with tempfile.TemporaryDirectory(prefix="streaming-transcode-") as tmp:
        workdir = Path(tmp) / "pass-1"
        workdir.mkdir()
        spool, clips, stems, encoded_at, pad_seconds = _encode_pass(
            ctx,
            bucket=bucket,
            key=key,
            upload_id=upload_id,
            asset_id=asset_id,
            settings=settings,
            workdir=workdir,
            attempt=1,
            spool_limit=spool_limit,
            topic=topic,
            transcript=transcript,
        )
        verified, reason = spool.verify()
        attempts = 1
        if not verified:
            # Not the completed object's bytes: encode again from the object itself.
            log.warning("STREAMING_TRANSCODE_REENCODE", extra={"reason": reason})
            workdir = Path(tmp) / "pass-2"
            workdir.mkdir()
            spool, clips, stems, encoded_at, pad_seconds = _encode_pass(
                ctx,
                bucket=bucket,
                key=key,
                upload_id=None,
                asset_id=asset_id,
                settings=settings,
                workdir=workdir,
                attempt=2,
                spool_limit=spool_limit,
                topic=topic,
                transcript=transcript,
            )
            verified, second = spool.verify()
            attempts = 2
            if not verified:
                raise NodePermanentError(f"completed object could not be verified: {second}")

        proxy_path = workdir / "proxy.mp4"
        remux_started = time.time()
        remux_to_mp4(_ffmpeg(), workdir / "full.fmp4", proxy_path)
        remux_seconds = round(time.time() - remux_started, 2)
        technical = {
            "mediaType": "video",
            "format": "mp4",
            "codec": "h264",
            "audio_codec": "aac",
            "size_bytes": proxy_path.stat().st_size,
            **_probe(proxy_path),
        }
        representation_id = f"rep-{uuid.uuid4().hex[:8]}"
        proxy_key = (
            f"tenant/{ctx.tenant_id}/assets/{asset_id}/representations/"
            f"{representation_id}/v1/proxy.mp4"
        )
        proxy_uri = ctx.s3.publish_managed_file(
            instance_id=ctx.instance_id,
            name="proxy.mp4",
            path=str(proxy_path),
            content_type="video/mp4",
            destination_uri=f"s3://{derived_bucket}/{proxy_key}",
        )

    proxy = {
        "uri": proxy_uri,
        "bucket": derived_bucket,
        "key": proxy_key,
        "origin": "managed",
        "components": [
            {
                "kind": "video",
                "format": "mp4",
                # The asset service takes a Location as {rootId, key} only.
                "locations": [derived_location(proxy_uri, bucket=derived_bucket)],
            }
        ],
        "technical": technical,
    }
    streaming = {
        "upload_id": upload_id,
        "mode": "upload" if upload_id else "object",
        "verified": True,
        "attempts": attempts,
        "reencode_reason": None if attempts == 1 else reason,
        "remux_seconds": remux_seconds,
        "pad_seconds": pad_seconds,
        "elapsed_seconds": round(time.time() - started, 1),
        "encoded_at": encoded_at,
    }
    log.info("STREAMING_TRANSCODE_COMPLETED", extra={"asset_id": asset_id, **streaming})
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "proxy": proxy,
            "clips": clips.published,
            "transcript_stems": stems.published if stems else [],
            "transcript_topic": transcript.topic,
            "clip_seconds": settings.clip_seconds,
            "segment_seconds": settings.segment_seconds,
            "clip_topic": topic,
            "streaming": streaming,
        }
    )
