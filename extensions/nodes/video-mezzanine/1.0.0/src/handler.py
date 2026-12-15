"""Video mezzanine node: an Apple ProRes copy of a source MediaConvert cannot read.

MediaConvert refuses some codecs outright (error 1030 "Video codec [ffv1] is not a
supported input video codec"): lossless archive codecs (FFV1, FFVHuff, UT Video,
MagicYUV), screen-capture codecs (ZMBV), Snow, and ProRes stored in Matroska. ffmpeg
decodes all of them. This node transcodes such a source to a ProRes ``.mov`` with PCM
audio, which MediaConvert reads, so the rest of the video pipeline (proxy, frame grabs,
scrub track) runs unchanged on the mezzanine.

**Where the bytes go.** The mezzanine is written to THIS step's folder in the pipeline
data bucket, tagged :data:`TRANSIENT_TAG` so the bucket's ``ExpireTransientWorkingCopies``
rule removes it after two days. It is a working copy: the pipeline's ``s3-copy`` step
copies it to the managed plane and ``representation-register`` records it on the asset
as ``master/mezzanine``. MediaConvert reads the working copy.

**The source is streamed, never staged.** As in ``audio-proxy``, ffmpeg reads the source
through a loopback range proxy (:class:`S3RangeProxy`), so a multi-gigabyte original
needs no local disk; only the mezzanine is on disk while it is written. ProRes is large
(422 is about 147 Mb/s at 1080p), so the task's ephemeral storage bounds how long a
source can be.

Which sources come here is decided upstream, by the pipeline's ``conditional-branch``
on the media-info ``video.codec_id``: this node transcodes whatever it is given.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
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
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = [
    "PRORES_PROFILES",
    "MissingSourceError",
    "S3RangeProxy",
    "build_ffmpeg_args",
    "handler",
    "parse_output_video",
    "redact_signed_urls",
    "resolve_source_uri",
]

logger = logging.getLogger(__name__)

#: ``prores_profile`` → (prores_ks ``-profile:v``, FourCC, pixel format).
PRORES_PROFILES: dict[str, tuple[int, str, str]] = {
    "prores_422_proxy": (0, "apco", "yuv422p10le"),
    "prores_422_lt": (1, "apcs", "yuv422p10le"),
    "prores_422": (2, "apcn", "yuv422p10le"),
    "prores_422_hq": (3, "apch", "yuv422p10le"),
    "prores_4444": (4, "ap4h", "yuva444p10le"),
    "prores_4444_xq": (5, "ap4x", "yuva444p10le"),
}
DEFAULT_PRORES_PROFILE = "prores_422"
MEZZANINE_NAME = "mezzanine.mov"
CONTENT_TYPE = "video/quicktime"

#: Object tag the pipeline data bucket's ``ExpireTransientWorkingCopies`` rule expires on
#: (the same tag ``mediaconvert-submit`` puts on its repaired working copies).
TRANSIENT_TAG = ("medialake:transient", "true")

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_SIGNED_URL_RE = re.compile(r"(https?://[^\s'\"]+?)\?[^\s'\"]*")
#: The output's video stream line, e.g.
#: ``Stream #0:0: Video: prores (HQ) (apch / 0x68637061), yuv422p10le, 640x360, ...``.
_OUTPUT_VIDEO_RE = re.compile(r"Stream #0:\d+.*?: Video: prores.*?, (\d{2,5})x(\d{2,5})")
_AUDIO_STREAM_RE = re.compile(r"Stream #\d+:\d+.*?: Audio:")


class MissingSourceError(ValueError):
    """Raised when no source video URI can be resolved."""


def _load_ffmpeg_exe() -> str:
    """The bundled static ffmpeg (indirected so tests run without it)."""
    import imageio_ffmpeg  # noqa: PLC0415

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


def parse_duration_seconds(ffmpeg_stderr: str) -> float | None:
    match = _DURATION_RE.search(ffmpeg_stderr or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return round(int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3)


def parse_output_video(ffmpeg_stderr: str) -> tuple[int, int] | None:
    """``(width, height)`` of the encoded ProRes stream, read off ffmpeg's output banner."""
    text = ffmpeg_stderr or ""
    out_at = text.find("Output #0")
    match = _OUTPUT_VIDEO_RE.search(text[out_at:] if out_at >= 0 else "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def redact_signed_urls(text: str) -> str:
    return _SIGNED_URL_RE.sub(r"\1?<redacted>", text or "")


class S3RangeProxy:
    """Loopback HTTP proxy forwarding ranged GETs to one S3 object via boto3.

    The same reader as ``audio-proxy``: the bundled static ffmpeg cannot resolve
    hostnames in the container, so it reads ``http://127.0.0.1:<port>/source`` and
    every Range request is forwarded to S3 by boto3. Binds 127.0.0.1 only, serves
    exactly one object, and lives for the ``with`` block.
    """

    def __init__(self, s3_client: Any, bucket: str, key: str) -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._key = key
        self._server: Any = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        import http.server  # noqa: PLC0415

        s3, bucket, key = self._s3, self._bucket, self._key

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def handle_one_request(self) -> None:
                try:
                    super().handle_one_request()
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

            def do_HEAD(self) -> None:  # noqa: N802
                try:
                    head = s3.head_object(Bucket=bucket, Key=key)
                except Exception:  # noqa: BLE001
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(head["ContentLength"]))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                range_header = self.headers.get("Range")
                kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
                if range_header:
                    kwargs["Range"] = range_header
                try:
                    obj = s3.get_object(**kwargs)
                except Exception:  # noqa: BLE001
                    self.send_error(416 if range_header else 404)
                    return
                try:
                    if range_header:
                        self.send_response(206)
                        self.send_header("Content-Range", obj["ContentRange"])
                    else:
                        self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(obj["ContentLength"]))
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    body = obj["Body"]
                    while True:
                        chunk = body.read(1 << 20)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    obj["Body"].close()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}/source"

    def __exit__(self, *exc_info: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {s3_uri!r}")
    bucket, _, key = s3_uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI (empty bucket or key): {s3_uri!r}")
    return bucket, key


def _subject_asset_id(ctx: NodeContext) -> str | None:
    subject = getattr(ctx, "subject", None)
    resolved = getattr(subject, "asset_id", None)
    if resolved:
        return str(resolved)
    ids = getattr(ctx, "subject_asset_ids", None) or []
    return str(ids[0]) if len(ids) == 1 else None


def resolve_asset_id(config: dict[str, Any], data: dict[str, Any], ctx: NodeContext) -> str:
    for value in (config.get("asset_id"), data.get("asset_id"), data.get("assetId")):
        if isinstance(value, str) and value.strip() and "{{" not in value:
            return value.strip()
    resolved = _subject_asset_id(ctx)
    if resolved:
        return resolved
    raise ValueError("Missing asset_id: set config.asset_id or run on an asset subject.")


#: What this node reads (also the manifest's ``consumes.accepts``).
SOURCE_ACCEPTS = ("source/original",)


def resolve_source_uri(config: dict[str, Any], asset_id: str, *, ctx: Any) -> str:
    """Config ``source_uri``, else the run's resolved subject, else a direct resolve.

    Never a location off the upstream payload (the reasoning is ``audio-proxy``'s:
    a URI on an event is a stale storage decision).
    """
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured
    subject = getattr(ctx, "subject", None)
    if subject is not None and getattr(subject, "asset_id", None) == asset_id:
        uri = subject.primary().uri
        if uri:
            return uri
    accessor = getattr(ctx, "assets", None)
    if accessor is not None:
        uri = accessor.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS)).primary().uri
        if uri:
            return uri
    raise MissingSourceError(
        f"Could not resolve source bytes for asset {asset_id!r}: no "
        f"{'/'.join(SOURCE_ACCEPTS)} representation, and no 'source_uri' was configured."
    )


def _remote_input_options() -> list[str]:
    return [
        "-seekable", "1",
        "-multiple_requests", "1",
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_on_network_error", "1",
        "-reconnect_delay_max", "10",
    ]  # fmt: skip


def _scale_filter(max_width: int) -> str:
    """Even dimensions (ProRes 4:2:2 needs an even width), at most ``max_width`` wide."""
    if max_width > 0:
        return f"scale=w='trunc(min(iw,{max_width})/2)*2':h=-2"
    return "scale=w='trunc(iw/2)*2':h='trunc(ih/2)*2'"


def build_ffmpeg_args(
    ffmpeg: str,
    src: str,
    dst_path: str,
    *,
    prores_profile: str,
    max_width: int,
    include_audio: bool,
    remote: bool = True,
) -> list[str]:
    """The ffmpeg command for the mezzanine.

    * The first video stream and, when ``include_audio``, every audio stream. Audio
      becomes 24-bit PCM, which MediaConvert reads in MOV whatever the source used.
    * ``-fps_mode passthrough`` keeps each frame's timestamp, so a variable-frame-rate
      source keeps its timing and duration.
    * ``-vendor apl0`` writes the vendor id Apple decoders expect in a ProRes stream.
    """
    profile_index, _fourcc, pix_fmt = PRORES_PROFILES[prores_profile]
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y"]
    if remote:
        args += _remote_input_options()
    # ffmpeg 7.0 still marks its VVC (H.266) decoder experimental; without this an
    # H.266 source fails with "Experimental feature".
    args += ["-strict", "experimental", "-i", src, "-map", "0:v:0"]
    if include_audio:
        args += ["-map", "0:a?", "-c:a", "pcm_s24le"]
    else:
        args += ["-an"]
    args += [
        "-c:v", "prores_ks",
        "-profile:v", str(profile_index),
        "-vendor", "apl0",
        "-pix_fmt", pix_fmt,
        "-vf", _scale_filter(max_width),
        "-fps_mode", "passthrough",
        "-map_metadata", "0",
        "-f", "mov",
        dst_path,
    ]  # fmt: skip
    return args


def _source_has_audio(ffmpeg: str, src: str) -> bool:
    result = _run_ffmpeg([ffmpeg, "-hide_banner", "-nostdin", *_remote_input_options(), "-i", src])
    return bool(_AUDIO_STREAM_RE.search(result.stderr or ""))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Transcode the source to a ProRes mezzanine in this step's folder.

    Returns:
        ``asset_id``, the original ``source_uri``, the ``mezzanine`` working copy (uri,
        bucket, key, content type, technical) and, at the top level, the mezzanine's
        ``technical`` for the downstream ``s3-copy`` to forward.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = resolve_asset_id(config, data, ctx)
    source_uri = resolve_source_uri(config, asset_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)

    prores_profile = str(config.get("prores_profile") or DEFAULT_PRORES_PROFILE)
    if prores_profile not in PRORES_PROFILES:
        raise ValueError(
            f"Unknown prores_profile {prores_profile!r}; expected one of {sorted(PRORES_PROFILES)}"
        )
    max_width = int(config.get("max_width") or 0)
    include_audio = config.get("include_audio", True) is not False

    staged_uri = ctx.s3.node_artifact_uri(ctx.instance_id, MEZZANINE_NAME)
    out_bucket, out_key = _parse_s3_uri(staged_uri)

    log.info(
        "video-mezzanine: transcoding to ProRes",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "prores_profile": prores_profile,
            "max_width": max_width,
            "source_codec_id": (data.get("video") or {}).get("codec_id")
            if isinstance(data.get("video"), dict)
            else None,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    ffmpeg = _load_ffmpeg_exe()
    with (
        tempfile.TemporaryDirectory(prefix="video-mezzanine-") as workdir,
        S3RangeProxy(ctx.s3.client, src_bucket, src_key) as source_url,
    ):
        has_audio = include_audio and _source_has_audio(ffmpeg, source_url)
        dst_path = os.path.join(workdir, MEZZANINE_NAME)
        result = _run_ffmpeg(
            build_ffmpeg_args(
                ffmpeg,
                source_url,
                dst_path,
                prores_profile=prores_profile,
                max_width=max_width,
                include_audio=has_audio,
            )
        )
        if result.returncode != 0:
            tail = redact_signed_urls((result.stderr or "")[-2000:])
            raise RuntimeError(f"ffmpeg ProRes transcode failed (exit {result.returncode}): {tail}")
        size_bytes = os.path.getsize(dst_path)
        # Streamed from disk in parts; tagged so the working copy expires once the
        # managed copy exists (the data bucket's ExpireTransientWorkingCopies rule).
        ctx.s3.client.upload_file(
            dst_path,
            out_bucket,
            out_key,
            ExtraArgs={
                "ContentType": CONTENT_TYPE,
                "Tagging": f"{TRANSIENT_TAG[0]}={TRANSIENT_TAG[1]}",
            },
        )

    _, fourcc, pix_fmt = PRORES_PROFILES[prores_profile]
    technical: dict[str, Any] = {
        "mediaType": "video",
        "format": "mov",
        "codec": prores_profile,
        "codec_tag": fourcc,
        "pixel_format": pix_fmt,
        "audio_codec": "pcm_s24le" if has_audio else None,
        "file_size_bytes": size_bytes,
        "size_bytes": size_bytes,
        "made_from": source_uri,
    }
    dims = parse_output_video(result.stderr)
    if dims:
        technical["width"], technical["height"] = dims
    duration = parse_duration_seconds(result.stderr)
    if duration is not None:
        technical["duration_seconds"] = duration

    log.info(
        "VIDEO_MEZZANINE_COMPLETED",
        extra={
            "journal_event": "VIDEO_MEZZANINE_COMPLETED",
            "asset_id": asset_id,
            "mezzanine_uri": staged_uri,
            "size_bytes": size_bytes,
            "prores_profile": prores_profile,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "mezzanine": {
                "uri": staged_uri,
                "bucket": out_bucket,
                "key": out_key,
                "content_type": CONTENT_TYPE,
                "technical": technical,
            },
            "technical": technical,
        }
    )
