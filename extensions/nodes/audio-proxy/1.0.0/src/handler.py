"""Audio proxy pipeline node (ffmpeg via imageio-ffmpeg).

Transcodes any ffmpeg-decodable source audio (WAV, FLAC, MP3, AIFF, OGG, WMA,
M4A, ...) — and the audio essence of any ffmpeg-decodable *video* source — into
a standardized **MP3 (.mp3)** viewing/listening proxy: broadly playable in
browsers and one of the file formats the Omakase player supports
(MP3/AAC/OGG/OPUS/WAV/FLAC — notably NOT .m4a, which its format resolver
rejects), and a compatible input for downstream AI analysis.

The proxy is written to the managed **Derived bucket** with a tenant-scoped,
identity-addressed key (mirroring ``image-proxy``) and emitted as a
ready-to-register managed component under ``output.proxy`` for the downstream
``representation-register`` (derive) node.

**1.1.0 — the source is streamed, never staged.** 1.0.0 pulled the whole source
object onto the Lambda's ``/tmp`` with ``download_file`` before handing the
local path to ffmpeg. The default video pipeline points this node at the SOURCE
ORIGINAL, so peak ``/tmp`` was ``source + mp3`` and the HEAVY profile only
grants 4096 MB: any source past roughly an hour of 10 Mbps 1080p (or a few
minutes of mezzanine) died with ``No space left on device`` inside the
download. 1.1.0 streams the source instead: ffmpeg reads it over HTTP so the
bytes are read over the wire in sequence and never land on disk — ``/tmp``
now holds only the MP3 (~58 MB per hour at 128 kbps stereo).

**The read goes through a loopback range proxy** (:class:`S3RangeProxy`), not
a presigned URL: the bundled static ffmpeg cannot resolve hostnames inside the
Lambda container (statically linked glibc has no working NSS — verified in the
Lambda base image, ``Failed to resolve hostname …: System error``), so a
presigned ``https://<bucket>.s3…`` URL never connects there. ffmpeg fetches
``http://127.0.0.1:<port>`` — numeric, no DNS — and the proxy forwards each
Range request to S3 via boto3, preserving the seeks ffmpeg needs for MP4/MOV
with a trailing ``moov`` atom. A pipe or a raw streaming body would not do.

**Video-only sources skip, not fail:** the input banner is probed first and a
source with no audio stream emits ``proxy: null`` + a ``skipped`` marker, so
the downstream ``representation-register`` no-ops and the rest of the video
pipeline completes (silent clips and screen recordings are normal content).

The finished MP3 is published with ``ctx.s3.publish_managed_file`` — staged in
the step folder (streamed from disk, never read into memory), then server-side
copied to the Derived location — so the output stays inspectable in step
evidence after the run.

Source resolution: config ``source_uri`` (an explicit override, typically an
execution-scoped intermediate an upstream node wrote) → the run's resolved SUBJECT,
which the middleware obtained from the Asset Service against this node's declared
``consumes.accepts``. Reading a location off the upstream payload is GONE, as is the
fabricated canonical-bucket path. A URI on an event is a cached authorization and
storage decision: it goes stale, it encodes a storage class that may since have
become Glacier, and it is only present at all when the trigger happened to be an
ingest — which is why two pipelines differing only in their trigger behaved
differently. The subject is a reference; the location is derived from it at use.

ffmpeg is provided by the container image (``imageio-ffmpeg`` bundles a static
binary); it is resolved lazily via :func:`_load_ffmpeg_exe` so unit tests can
inject a fake without the binary present.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import uuid
from typing import Any

# Add src to path for sibling module imports (parity with other Python nodes).
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside the container image
# (unit tests / local runs). In the built container the middleware is COPYed to
# the task root, so this fallback is a no-op there.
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
from medialake_node_core.locations import derived_location  # noqa: E402

__all__ = [
    "MissingSourceError",
    "S3RangeProxy",
    "handler",
    "redact_signed_urls",
    "resolve_source_uri",
]

logger = logging.getLogger(__name__)

DEFAULT_BITRATE_KBPS = 128
DEFAULT_SAMPLE_RATE = 48000
DEFAULT_CHANNELS = 2

# "  Duration: 00:03:25.43, start: ..." in ffmpeg stderr.
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")

#: Matches the query string of an http(s) URL so SigV4 material
#: (``X-Amz-Signature``, ``X-Amz-Security-Token``) never reaches a log or an
#: exception message — ffmpeg echoes its input URL verbatim on failure.
_SIGNED_URL_RE = re.compile(r"(https?://[^\s'\"]+?)\?[^\s'\"]*")


class MissingSourceError(ValueError):
    """Raised when no source audio URI can be resolved."""


# ---------------------------------------------------------------------------
# ffmpeg loader (indirected for testability)
# ---------------------------------------------------------------------------


def _load_ffmpeg_exe() -> str:
    """Return the path of the bundled static ffmpeg binary.

    Isolated in a function so unit tests can monkeypatch it and run without the
    imageio-ffmpeg package / native binary installed.
    """
    import imageio_ffmpeg  # noqa: PLC0415

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    """Run ffmpeg (indirected for testability)."""
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


def parse_duration_seconds(ffmpeg_stderr: str) -> float | None:
    """Parse the source duration from ffmpeg's stderr banner, if present."""
    match = _DURATION_RE.search(ffmpeg_stderr or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return round(int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3)


# ---------------------------------------------------------------------------
# Streamed source input (presigned HTTPS -> ffmpeg)
# ---------------------------------------------------------------------------


def redact_signed_urls(text: str) -> str:
    """Strip query strings from any http(s) URL in ``text``.

    ffmpeg quotes its input URL back in error output, and this node's input is
    a presigned S3 URL — the query string carries ``X-Amz-Signature`` and
    ``X-Amz-Security-Token``. Everything derived from ffmpeg's stderr goes
    through here before it reaches CloudWatch or an exception message.
    """
    return _SIGNED_URL_RE.sub(r"\1?<redacted>", text or "")


class S3RangeProxy:
    """Loopback HTTP proxy forwarding ranged GETs to one S3 object via boto3.

    **Why this exists (verified in the Lambda base image):** the imageio-ffmpeg
    static build cannot resolve hostnames inside the Lambda container — a
    statically linked glibc has no working NSS, so every ``https://`` fetch
    dies with ``Failed to resolve hostname …: System error`` before a single
    byte is read. Handing ffmpeg a presigned S3 URL therefore never worked in
    the runtime it ships in, even though it works with a dynamically linked
    ffmpeg on a workstation.

    ffmpeg instead reads ``http://127.0.0.1:<port>/source`` — a numeric
    loopback address needs no DNS — and every request is forwarded to S3 by
    boto3 (which resolves and signs exactly like the rest of the node). Range
    requests pass through, so ffmpeg can still seek to a trailing ``moov``
    atom; the streaming property is preserved end to end and the source bytes
    still never land on /tmp.

    The server binds 127.0.0.1 only, serves exactly the one configured object
    on an ephemeral port, and lives for the duration of the ``with`` block.
    """

    def __init__(self, s3_client: Any, bucket: str, key: str) -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._key = key
        self._server: Any = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        import http.server  # noqa: PLC0415 — stdlib, deferred to keep cold import lean

        s3, bucket, key = self._s3, self._bucket, self._key

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:  # noqa: D102 — silence stdlib logging
                pass

            def handle_one_request(self) -> None:
                """Swallow the reset ffmpeg causes on every seek.

                ffmpeg abandons a keep-alive connection mid-response each time
                it seeks, so the reset surfaces in ``socketserver``'s own
                request loop rather than inside ``do_GET`` — which prints a
                full traceback per seek and made a real run's log 118 lines of
                noise around 3 lines of signal. The bytes are still delivered;
                only the teardown is untidy, so it is logged at debug and
                dropped.
                """
                try:
                    super().handle_one_request()
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

            def do_HEAD(self) -> None:  # noqa: N802 — stdlib naming
                try:
                    head = s3.head_object(Bucket=bucket, Key=key)
                except Exception:  # noqa: BLE001 — surface as a plain 404 to ffmpeg
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(head["ContentLength"]))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802 — stdlib naming
                range_header = self.headers.get("Range")
                kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
                if range_header:
                    kwargs["Range"] = range_header
                try:
                    obj = s3.get_object(**kwargs)
                except Exception:  # noqa: BLE001 — invalid range / missing object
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
                    # ffmpeg closes mid-body after every seek — expected.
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


# ---------------------------------------------------------------------------
# S3 URI helpers + robust source resolution (parity with image-proxy)
# ---------------------------------------------------------------------------


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Parse ``s3://bucket/key`` into ``(bucket, key)``."""
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {s3_uri!r}")
    rest = s3_uri[len("s3://") :]
    if "/" not in rest:
        raise ValueError(f"Invalid S3 URI (no key): {s3_uri!r}")
    idx = rest.index("/")
    bucket, key = rest[:idx], rest[idx + 1 :]
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI (empty bucket or key): {s3_uri!r}")
    return bucket, key


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _subject_asset_id(ctx: NodeContext) -> str | None:
    """The run's subject asset id, as resolved by the middleware.

    Last resort behind config and payload, and it is what makes the declared
    ``consumes.subject`` contract usable past the first hop. The trigger worker's
    seeded input carries a flat ``assetId`` for ENTRY nodes, so a node wired
    DOWNSTREAM of another — whose output need not carry an asset id — was otherwise
    rejected for want of an id that was already on the context.

    Only a SINGLE subject is used. Several means the run fans out and this node
    cannot know which one it is for; the middleware already refuses that shape for a
    declaring node, so returning ``None`` here keeps the two consistent rather than
    silently picking the first.
    """
    subject = getattr(ctx, "subject", None)
    resolved = getattr(subject, "asset_id", None)
    if resolved:
        return str(resolved)
    ids = getattr(ctx, "subject_asset_ids", None) or []
    return str(ids[0]) if len(ids) == 1 else None


def resolve_asset_identity(data: dict[str, Any], ctx: NodeContext) -> tuple[str | None, str]:
    """Resolve ``(asset_id, tenant_id)`` from the upstream payload / context."""
    detail = _as_record(data.get("detail"))
    asset_id = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
        or _subject_asset_id(ctx)
        or None
    )
    tenant_id = detail.get("tenant_id") or data.get("tenant_id") or ctx.tenant_id or ""
    return asset_id, tenant_id


#: What this node reads. Declared in the manifest as ``consumes.accepts`` too; the
#: middleware pre-resolves from that, and this constant is the fallback path used
#: when the node runs on an EXPLICIT config asset_id rather than the run's subject.
SOURCE_ACCEPTS = ("source/original",)


def resolve_source_uri(
    config: dict[str, Any],
    data: dict[str, Any],
    asset_id: str | None,
    tenant_id: str,
    *,
    ctx: Any = None,
) -> str:
    """Resolve the source audio ``s3://`` URI.

    Priority:

    1. An explicit config ``source_uri`` — the author pointing at specific bytes,
       typically an intermediate an upstream node just wrote.
    2. The middleware-resolved SUBJECT (``ctx.subject``), which came from the Asset
       Service against this node's declared ``accepts``.
    3. A direct resolve for an explicit config ``asset_id`` that is not the run's
       subject.

    What is deliberately NOT here any more: reading a location off the upstream
    payload (``detail.uri`` / ``location.uri`` / ``s3_uri`` / ``bucket``+``key``).
    A URI on an event is a cached authorization and storage decision — it goes
    stale, it encodes a storage class that may since have changed to Glacier, and
    it is only present at all when the trigger happened to be an ingest. Two
    pipelines differing only in their trigger behaved differently for exactly that
    reason. The subject is a reference; the location is derived from it, here, now.
    """
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured

    subject = getattr(ctx, "subject", None)
    if subject is not None and getattr(subject, "asset_id", None) == asset_id:
        return subject.primary().uri or ""

    accessor = getattr(ctx, "assets", None)
    if accessor is not None and asset_id:
        resolved = accessor.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
        uri = resolved.primary().uri
        if uri:
            return uri

    raise MissingSourceError(
        f"Could not resolve source bytes for asset {asset_id!r} (tenant {tenant_id!r}). "
        f"The Asset Service has no {'/'.join(SOURCE_ACCEPTS)} representation for it, and "
        "no explicit 'source_uri' was configured. This node does NOT read a location off "
        "the upstream payload: a URI on an event is a cached authorization and storage "
        "decision that goes stale, and it is only present when the trigger happened to be "
        "an ingest — which is why two pipelines differing only in their trigger behaved "
        "differently. Register the source representation, or set 'source_uri' explicitly."
    )


def _derived_key(tenant_id: str, asset_id: str, representation_id: str, filename: str) -> str:
    """Tenant-first, identity-addressed Derived key (parity with ``image-proxy``)."""
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/v1/{filename}"


# ---------------------------------------------------------------------------
# Transcode
# ---------------------------------------------------------------------------


def _remote_input_options() -> list[str]:
    """ffmpeg input options for reading the source through the loopback proxy.

    * ``seekable 1`` — the proxy forwards Range requests to S3, and ffmpeg
      needs to seek to parse containers whose index sits at the end (MP4/MOV
      ``moov`` atom). A non-seekable stream would fail on exactly the
      mezzanine formats this node exists to handle.
    * ``multiple_requests 1`` — keep the connection alive across those ranged
      reads instead of reconnecting per request.
    * ``reconnect*`` — a full-length demux of a large original is a
      minutes-long sequential read; without these a single transient hiccup
      loses the whole invocation instead of resuming at the current offset.

    No TLS options: the hop to 127.0.0.1 is plain HTTP inside the sandbox, and
    the proxy's boto3 leg to S3 carries normal SDK TLS verification.
    """
    return [
        "-seekable",
        "1",
        "-multiple_requests",
        "1",
        "-reconnect",
        "1",
        "-reconnect_streamed",
        "1",
        "-reconnect_on_network_error",
        "1",
        "-reconnect_delay_max",
        "10",
    ]


#: An audio stream line in ffmpeg's input banner, e.g.
#: ``Stream #0:1[0x2](und): Audio: aac (LC) ...``.
_AUDIO_STREAM_RE = re.compile(r"Stream #\d+:\d+.*?: Audio:")


def probe_has_audio_stream(src: str, *, remote: bool = False) -> bool:
    """True when ffmpeg sees at least one audio stream in ``src``.

    Uses ffmpeg's input banner (``-i`` with no output exits non-zero but still
    prints every stream) rather than ffprobe, which the bundled static build
    does not ship. Over HTTPS this reads only the container header/index — the
    probe quits before demuxing any essence, so it costs one short ranged
    read, not a second pass over the source.

    Video-only sources — silent clips, screen recordings, security footage —
    are common and must not be treated as transcode errors.
    """
    ffmpeg = _load_ffmpeg_exe()
    args = [ffmpeg, "-hide_banner", "-nostdin"]
    if remote:
        args += _remote_input_options()
    args += ["-i", src]
    result = _run_ffmpeg(args)
    return bool(_AUDIO_STREAM_RE.search(result.stderr or ""))


def _transcode_to_mp3(
    src: str,
    dst_path: str,
    *,
    bitrate_kbps: int,
    sample_rate: int,
    channels: int,
    remote: bool = False,
) -> float | None:
    """Transcode the source to MP3; return the parsed source duration.

    MP3 (libmp3lame, bundled in the imageio-ffmpeg static build) rather than
    AAC/.m4a: the Omakase player's format resolver supports MP3/AAC/OGG/OPUS/
    WAV/FLAC by extension and rejects ``.m4a`` outright.

    Args:
        src: Input handed to ffmpeg — an ``https://`` URL when ``remote``,
            otherwise a local path.
        dst_path: Local path for the MP3. Kept local (not a pipe) so the muxer
            can seek back and finalise the Xing/LAME header that carries the
            frame count — without it players lose accurate duration and
            seeking.
        remote: Whether to apply the HTTPS reader options.

    Raises:
        RuntimeError: When ffmpeg exits non-zero. The stderr tail is redacted
            because ffmpeg echoes the presigned input URL.
    """
    ffmpeg = _load_ffmpeg_exe()
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y"]
    if remote:
        args += _remote_input_options()
    args += [
        "-i",
        src,
        "-vn",  # never carry video/cover-art streams into the proxy
        "-map_metadata",
        "-1",  # strip source metadata from the delivery proxy
        "-c:a",
        "libmp3lame",
        "-b:a",
        f"{bitrate_kbps}k",
        "-ar",
        str(sample_rate),
        "-ac",
        str(channels),
        dst_path,
    ]
    result = _run_ffmpeg(args)
    if result.returncode != 0:
        tail = redact_signed_urls((result.stderr or "")[-2000:])
        raise RuntimeError(f"ffmpeg transcode failed (exit {result.returncode}): {tail}")
    return parse_duration_seconds(result.stderr)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Generate + persist an MP3 proxy for the source audio.

    Returns:
        NodeOutput whose ``data`` carries a ``proxy`` managed component (ready
        for representation-register), plus ``asset_id`` and the forwarded
        ``source_uri``.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id_cfg = config.get("asset_id")
    resolved_asset_id, tenant_id = resolve_asset_identity(data, ctx)
    asset_id = (asset_id_cfg or "").strip() or resolved_asset_id
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.asset_id or an "
            "ingest payload carrying detail.asset_id."
        )

    source_uri = resolve_source_uri(config, data, asset_id, tenant_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)

    bitrate_kbps = int(config.get("audio_bitrate_kbps") or DEFAULT_BITRATE_KBPS)
    sample_rate = int(config.get("sample_rate") or DEFAULT_SAMPLE_RATE)
    channels = int(config.get("channels") or DEFAULT_CHANNELS)

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    log.info(
        "audio-proxy: transcoding to MP3 (streamed source)",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "input_mode": "stream",
            "bitrate_kbps": bitrate_kbps,
            "sample_rate": sample_rate,
            "channels": channels,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    proxy_rep = f"rep-{uuid.uuid4().hex[:8]}"
    proxy_key = _derived_key(tenant_id, asset_id, proxy_rep, "proxy.mp3")

    with (
        tempfile.TemporaryDirectory(prefix="audio-proxy-") as workdir,
        # 1. Read the source over a loopback range proxy. The bytes are never
        #    staged on /tmp — a full-length original can be tens of GB and the
        #    profile grants 4096 MB, which is what made 1.0.0 fail on long
        #    assets. The proxy (not a presigned URL) is what makes streaming
        #    actually work in Lambda: the static ffmpeg build cannot resolve
        #    hostnames there, see S3RangeProxy.
        S3RangeProxy(ctx.s3.client, src_bucket, src_key) as source_url,
    ):
        # 2. Skip — not fail — when the source has no audio stream. This node
        #    runs as the stem extractor inside the video pipeline, and
        #    video-only sources (silent clips, screen recordings) are normal
        #    content, not errors. The probe reads only the container header
        #    over the same presigned URL. Emitting no ``proxy`` component
        #    makes the downstream representation-register a no-op, so the
        #    rest of the pipeline (proxy, scrub, poster) completes untouched.
        if not probe_has_audio_stream(source_url, remote=True):
            log.info(
                "AUDIO_PROXY_SKIPPED",
                extra={
                    "journal_event": "AUDIO_PROXY_SKIPPED",
                    "reason": "no_audio_stream",
                    "asset_id": asset_id,
                    "source_uri": source_uri,
                    "correlation_id": ctx.correlation_id,
                },
            )
            return NodeOutput(
                data={
                    "asset_id": asset_id,
                    "source_uri": source_uri,
                    "proxy": None,
                    "skipped": {
                        "reason": "no_audio_stream",
                        "detail": (
                            "Source contains no audio stream; no proxy was "
                            "produced and downstream registration is a no-op."
                        ),
                    },
                }
            )

        # 3. Transcode to MP3. Only the (small, bounded) proxy is on disk.
        dst_path = os.path.join(workdir, "proxy.mp3")
        duration_seconds = _transcode_to_mp3(
            source_url,
            dst_path,
            bitrate_kbps=bitrate_kbps,
            sample_rate=sample_rate,
            channels=channels,
            remote=True,
        )
        proxy_size_bytes = os.path.getsize(dst_path)

        # 4. Publish the proxy: stage it in THIS step's folder, then copy it
        #    to the Derived bucket (managed origin, tenant key). The staged
        #    copy is what makes the output inspectable in step evidence after
        #    the run; it expires with the 90-day execution lifecycle.
        #    publish_managed_file streams from disk (upload_file) rather than
        #    holding the whole MP3 in memory, so a multi-hour stem costs no
        #    headroom — the Derived copy is then a server-side CopyObject.
        proxy_uri = ctx.s3.publish_managed_file(
            instance_id=ctx.instance_id,
            name="proxy.mp3",
            path=dst_path,
            content_type="audio/mpeg",
            destination_uri=f"s3://{derived_bucket}/{proxy_key}",
        )

    technical: dict[str, Any] = {
        "mediaType": "audio",
        "format": "mp3",
        "codec": "mp3",
        "bit_rate_kbps": bitrate_kbps,
        "sample_rate": sample_rate,
        "channels": channels,
        "size_bytes": proxy_size_bytes,
    }
    if duration_seconds is not None:
        technical["duration_seconds"] = duration_seconds

    proxy_component = {
        "uri": proxy_uri,
        "bucket": derived_bucket,
        "key": proxy_key,
        "origin": "managed",
        "components": [
            {
                "kind": "audio",
                "format": "mp3",
                "locations": [derived_location(proxy_uri, bucket=derived_bucket)],
            }
        ],
        "technical": technical,
    }

    log.info(
        "AUDIO_PROXY_COMPLETED",
        extra={
            "journal_event": "AUDIO_PROXY_COMPLETED",
            "asset_id": asset_id,
            "proxy_uri": proxy_uri,
            "duration_seconds": duration_seconds,
            # Confirms the streamed reader is live — a staged read is what
            # exhausted /tmp on long assets in 1.0.0.
            "input_mode": "stream",
            "proxy_size_bytes": proxy_size_bytes,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI for composability in linear chains.
            "source_uri": source_uri,
            "proxy": proxy_component,
        }
    )
