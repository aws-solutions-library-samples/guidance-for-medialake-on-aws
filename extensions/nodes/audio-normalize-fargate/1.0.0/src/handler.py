"""Audio normalize pipeline node (ffmpeg via imageio-ffmpeg).

Decodes any ffmpeg-decodable source audio — and the audio essence of any
ffmpeg-decodable *video* source — into a canonical **PCM WAV analysis
master**: deterministic decode, explicit sample rate (default 44.1 kHz) and
channel layout (default stereo). Timing-sensitive audio-intelligence models
(beat/downbeat tracking, structure analysis, source separation) must never
read a lossy container directly: MP3 decoders introduce 20-40 ms offsets that
shift every downstream timestamp. Every audio-intelligence model reads this
WAV, never the source.

Optionally also emits a **16 kHz mono** PCM derivative — the input profile
speech/lyrics models expect — transcoded from the *local* analysis master so
the source is decoded exactly once.

Both outputs are written to the managed **Derived bucket** with tenant-scoped,
identity-addressed keys and emitted as ready-to-register managed components
(``output.normalized`` / ``output.asr_derivative``) for the downstream
``representation-register`` (derive) node, mirroring ``audio-proxy``.

**The source is streamed, never staged** (parity with ``audio-proxy`` 1.1.0):
ffmpeg reads through a loopback :class:`S3RangeProxy` because the bundled
static ffmpeg cannot resolve hostnames inside the Lambda container, so a
presigned URL never connects there. Only the (bounded) WAV outputs touch
``/tmp`` — the HEAVY profile grants the 10240 MB ceiling, which holds ~7 hours
of 44.1 kHz stereo 16-bit PCM.

**Video-only sources skip, not fail:** the input banner is probed first and a
source with no audio stream emits ``normalized: null`` + a ``skipped`` marker,
so downstream registration and analysis no-op (mixed audio+video pipelines are
the normal deployment of this node).

ffmpeg is provided by the container image (``imageio-ffmpeg`` bundles a static
binary); it is resolved lazily via :func:`_load_ffmpeg_exe` so unit tests can
inject a fake without the binary present.


Changes from 1.0.0 (news-persona decomposition, story B-5)
-----------------------------------------------------------
* **The source is a resolved representation, never a guessed path.** 1.0.0 fell
  back to fabricating ``s3://{CONTENT_BUCKET}/tenants/{t}/assets/{a}`` when the
  upstream payload named no location — a key that has never existed in the intake
  layout, so the "fallback" was a guaranteed 404 several minutes into the run.
  1.1.0 declares ``consumes.subject`` and resolves the asset's ``source/original``
  through the Asset Service (``ctx.assets.resolve_subject``) when neither
  ``source_uri`` nor the upstream payload names the bytes. The resolved
  representation's id is emitted as ``output.source_representation_id`` so the
  downstream ``representation-register`` can record exact lineage.
* ``emit_analysis_master`` (default ``true`` = 1.0.0 behaviour). Off, only the
  16 kHz mono ASR derivative is published: the 44.1/48 kHz master is still decoded
  locally as the intermediate but never written to Derived, because once stems are
  opt-out nothing consumes it. Requires ``emit_asr_derivative``.
* ``deterministic: true`` in the manifest: same source bytes + same config →
  byte-identical WAVs on the same content-addressed keys.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import wave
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

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    SubjectUnavailableError,
    node_handler,
    rep_identity,
    rep_reuse,
)
from medialake_node_core.locations import derived_location  # noqa: E402

__all__ = [
    "MissingSourceError",
    "S3RangeProxy",
    "handler",
    "redact_signed_urls",
    "resolve_source_uri",
]

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE_RATE = 44100
DEFAULT_CHANNELS = 2

ASR_SAMPLE_RATE = 16000
ASR_CHANNELS = 1

#: What this node reads when nothing upstream names the bytes: the ingested
#: source, resolved through the Asset Service. Mirrors ``consumes.accepts`` in the
#: manifest. Spelled here rather than imported because node packages do not carry
#: the Asset Service layer.
SOURCE_ACCEPTS: tuple[str, ...] = ("source/original",)

# "  Duration: 00:03:25.43, start: ..." in ffmpeg stderr.
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")

#: Matches the query string of an http(s) URL so SigV4 material never reaches
#: a log or an exception message — ffmpeg echoes its input URL on failure.
_SIGNED_URL_RE = re.compile(r"(https?://[^\s'\"]+?)\?[^\s'\"]*")

#: An audio stream line in ffmpeg's input banner.
_AUDIO_STREAM_RE = re.compile(r"Stream #\d+:\d+.*?: Audio:")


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


def redact_signed_urls(text: str) -> str:
    """Strip query strings from any http(s) URL in ``text``.

    ffmpeg quotes its input URL back in error output; everything derived from
    ffmpeg's stderr goes through here before it reaches CloudWatch or an
    exception message.
    """
    return _SIGNED_URL_RE.sub(r"\1?<redacted>", text or "")


# ---------------------------------------------------------------------------
# Streamed source input (loopback range proxy -> ffmpeg)
# ---------------------------------------------------------------------------


class S3RangeProxy:
    """Loopback HTTP proxy forwarding ranged GETs to one S3 object via boto3.

    The imageio-ffmpeg static build cannot resolve hostnames inside the Lambda
    container (statically linked glibc has no working NSS), so a presigned
    ``https://<bucket>.s3…`` URL never connects there. ffmpeg instead reads
    ``http://127.0.0.1:<port>/source`` — a numeric loopback address needs no
    DNS — and every request is forwarded to S3 by boto3. Range requests pass
    through, so ffmpeg can still seek (MP4/MOV trailing ``moov`` atom); the
    source bytes never land on /tmp.

    The server binds 127.0.0.1 only, serves exactly the one configured object
    on an ephemeral port, and lives for the duration of the ``with`` block.
    (Verbatim parity with ``audio-proxy`` 1.1.0.)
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
# S3 URI helpers + robust source resolution (parity with audio-proxy)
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


def _first_s3_uri(*candidates: Any) -> str | None:
    for c in candidates:
        if isinstance(c, str) and c.startswith("s3://"):
            return c
    return None


def resolve_asset_identity(data: dict[str, Any], ctx: NodeContext) -> tuple[str | None, str]:
    """Resolve ``(asset_id, tenant_id)`` from the upstream payload / context."""
    detail = _as_record(data.get("detail"))
    asset_id = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
        or None
    )
    tenant_id = detail.get("tenant_id") or data.get("tenant_id") or ctx.tenant_id or ""
    return asset_id, tenant_id


def resolve_source_uri(
    config: dict[str, Any],
    data: dict[str, Any],
    asset_id: str | None,
    tenant_id: str,  # noqa: ARG001 — kept for the 1.0.0 call shape
    *,
    assets: Any = None,
) -> tuple[str, str | None]:
    """Resolve the source audio ``s3://`` URI and, when known, its representation id.

    Priority: explicit config ``source_uri`` → upstream payload location fields →
    the asset's ``source/original`` representation resolved through the Asset
    Service (``assets.resolve_subject``). Returns ``(uri, representation_id)``;
    the id is ``None`` for the first two paths, which name bytes without saying
    which representation they belong to.

    There is deliberately no path-fabrication fallback any more. 1.0.0 built
    ``s3://{CONTENT_BUCKET}/tenants/{t}/assets/{a}`` when nothing else matched — a
    key the intake layout has never produced, so it failed minutes later inside
    ffmpeg with a 404 rather than here with a reason.
    """
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured, None

    detail = _as_record(data.get("detail"))
    detail_location = _as_record(detail.get("location"))
    detail_storage = _as_record(detail.get("storage_location"))

    from_detail = _first_s3_uri(
        detail.get("uri"),
        detail.get("s3_uri"),
        detail_location.get("uri"),
        detail_storage.get("uri"),
    )
    if from_detail:
        return from_detail, None

    from_data = _first_s3_uri(data.get("s3_uri"), data.get("uri"), data.get("source_uri"))
    if from_data:
        return from_data, None

    if isinstance(data.get("bucket"), str) and isinstance(data.get("key"), str):
        return f"s3://{data['bucket']}/{data['key']}", None

    if assets is not None and asset_id:
        try:
            subject = assets.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
        except SubjectUnavailableError as exc:
            raise MissingSourceError(
                f"audio-normalize: the asset {asset_id!r} has no readable "
                f"{'/'.join(SOURCE_ACCEPTS)} representation — {exc}"
            ) from exc
        component = subject.primary()
        if not component.uri or not component.uri.startswith("s3://"):
            raise MissingSourceError(
                f"audio-normalize: resolved {subject.representation_id!r} on {asset_id!r} "
                f"has no s3:// location to stream from (got {component.uri!r})."
            )
        return component.uri, subject.representation_id

    raise MissingSourceError(
        "Could not resolve a source s3:// URI from config (source_uri) or the "
        "upstream payload (detail.uri / location.uri / s3_uri / bucket+key), and "
        "no asset id + asset accessor were available to resolve the source/original "
        "representation."
    )


def _derived_key(
    tenant_id: str, asset_id: str, representation_id: str, filename: str, content_hash: str = ""
) -> str:
    """Tenant-first, identity-addressed Derived key.

    The last segment is content-addressed rather than the estate's hardcoded ``v1`` (see
    ``rep_identity.content_segment``). This node is identity-addressed, so a re-render
    targets the representation it produced last time — on a fixed key that would mean
    overwriting the bytes the current version's record still describes. Content-addressing
    keeps every render's bytes at their own key, which is what makes a version record
    resolvable after a newer render exists.

    This diverges from ``s3-copy``/``image-proxy``/``audio-proxy``, which keep ``v1``. That
    divergence is deliberate and narrow: those producers mint a fresh uuid4 id per run, so
    each run already writes under a new ``representations/{id}/`` prefix and can never
    overwrite an earlier version — there is nothing for content-addressing to protect. The
    segment is self-describing either way, and nothing reads these prefixes by convention;
    consumers resolve bytes through the catalog's location rows.
    """
    segment = rep_identity.content_segment(content_hash)
    return (
        f"tenant/{tenant_id}/assets/{asset_id}"
        f"/representations/{representation_id}/{segment}/{filename}"
    )


# ---------------------------------------------------------------------------
# Probe + normalize
# ---------------------------------------------------------------------------


def _remote_input_options() -> list[str]:
    """ffmpeg input options for reading the source through the loopback proxy.

    Same rationale as ``audio-proxy``: ``seekable``/``multiple_requests`` for
    ranged container parsing, ``reconnect*`` so a transient hiccup resumes
    instead of losing a minutes-long sequential read.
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


def probe_has_audio_stream(src: str, *, remote: bool = False) -> bool:
    """True when ffmpeg sees at least one audio stream in ``src``.

    Uses ffmpeg's input banner (``-i`` with no output exits non-zero but still
    prints every stream) rather than ffprobe, which the bundled static build
    does not ship. The probe reads only the container header/index.
    """
    has_audio, _ = probe_source(src, remote=remote)
    return has_audio


def probe_source(src: str, *, remote: bool = False) -> tuple[bool, float | None]:
    """``(has_audio_stream, duration_seconds)`` from ONE ffmpeg header read.

    Both facts come out of the same input banner, and a partial clip needs the duration
    BEFORE the transcode that would otherwise report it — ``resolve_mark_in_out`` validates
    ``markInOut`` against the source length, and the transcode is the thing being told what
    to clip. Two probes for two facts would double the header read for nothing.
    """
    ffmpeg = _load_ffmpeg_exe()
    args = [ffmpeg, "-hide_banner", "-nostdin"]
    if remote:
        args += _remote_input_options()
    args += ["-i", src]
    result = _run_ffmpeg(args)
    stderr = result.stderr or ""
    return bool(_AUDIO_STREAM_RE.search(stderr)), parse_duration_seconds(stderr)


#: m2cv6's floor for a partial clip. Below this it disables partial processing rather than
#: refusing: a sub-10-second clip is not enough audio to diarize, and the honest response to
#: "diarize these 4 seconds" is to do the whole asset instead of failing.
MIN_PARTIAL_SECONDS = 10.0


def resolve_mark_in_out(
    use_partial: bool, mark_in_out: Any, duration_sec: float | None
) -> tuple[bool, list[float]]:
    """m2cv6's ``resolve_mark_in_out``, decision for decision.

    Returns ``(use_partial, [mark_in, mark_out])``, with ``[0, 0]`` meaning "the whole
    asset". The behaviour worth restating because it is not obvious:

    * **A short asset silently disables partial processing** rather than failing. Below
      :data:`MIN_PARTIAL_SECONDS` there is not enough audio to diarize a clip of, and doing
      the whole (already short) asset is what the caller wanted anyway.
    * **``mark_out`` is CLAMPED to the duration, but ``mark_in`` is not.** A mark_in at or
      past the end is a caller error with no sensible interpretation — clamping it would
      silently process a different region than was asked for.
    * **The resulting clip must still be at least 10 seconds.** Both after clamping and
      measured from ``mark_in`` to the end, because either can be the binding constraint.

    m2cv6 rounds the duration half-up before comparing (``floor(d + 0.5)``), which this
    reproduces: at a duration of 10.4 s it treats the asset as 10 s and disables partial.

    Raises:
        NodeContractError: On a mark_in past the end, or a clip shorter than 10 s.
    """
    if not use_partial:
        return False, [0.0, 0.0]

    if not isinstance(mark_in_out, (list, tuple)) or len(mark_in_out) != 2:
        raise NodeContractError(
            f"markInOut must be a two-element [in, out] in seconds, got {mark_in_out!r}"
        )
    try:
        mark_in = float(mark_in_out[0])
        mark_out = float(mark_in_out[1])
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"markInOut values must be numbers: {exc}") from exc
    if mark_in < 0:
        raise NodeContractError(f"markInOut start must be >= 0, got {mark_in}")

    if duration_sec is None:
        # Nothing probed the media, so none of the bounds below can be checked. Refuse
        # rather than clip blind: a clip against an unknown duration can silently be the
        # whole asset, or empty.
        raise NodeContractError(
            "usePartial needs a known source duration to validate markInOut against, and "
            "none was probed. Set durationSeconds, or leave usePartial off."
        )

    content_duration = math.floor(duration_sec + 0.5)
    if content_duration <= MIN_PARTIAL_SECONDS:
        return False, [0.0, 0.0]

    if mark_in >= content_duration:
        raise NodeContractError(
            f"markInOut start {mark_in}s is at or past the {content_duration}s source — "
            "clamping it would silently process a different region than was asked for"
        )
    if (content_duration - mark_in) < MIN_PARTIAL_SECONDS:
        raise NodeContractError(
            f"only {content_duration - mark_in}s remains after markInOut start {mark_in}s, "
            f"below the {MIN_PARTIAL_SECONDS}s minimum for a partial clip"
        )

    mark_out = min(mark_out, float(content_duration))
    if (mark_out - mark_in) < MIN_PARTIAL_SECONDS:
        raise NodeContractError(
            f"the clip {mark_in}s-{mark_out}s is {mark_out - mark_in}s, below the "
            f"{MIN_PARTIAL_SECONDS}s minimum for a partial clip"
        )
    return True, [mark_in, mark_out]


def _transcode_to_wav(
    src: str,
    dst_path: str,
    *,
    sample_rate: int,
    channels: int,
    remote: bool = False,
    clip: list[float] | None = None,
) -> float | None:
    """Decode/resample the source to PCM WAV; return the parsed source duration.

    ``pcm_s16le`` — canonical, universally readable, and what the
    audio-intelligence model containers expect. No bitrate knob: PCM is
    determined entirely by rate × channels × sample width.

    Raises:
        RuntimeError: When ffmpeg exits non-zero. The stderr tail is redacted
            because ffmpeg echoes its input URL.
    """
    ffmpeg = _load_ffmpeg_exe()
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y"]
    if remote:
        args += _remote_input_options()
    # `-ss` BEFORE `-i` is an input seek: ffmpeg jumps in the container rather than
    # decoding and discarding everything up to the mark. On a 10-minute asset clipped to
    # its last minute that is the difference between one minute of decoding and ten. `-to`
    # after the input is measured on the OUTPUT timeline, which after an input seek is
    # relative to the seek point — hence the subtraction rather than passing mark_out.
    if clip:
        args += ["-ss", f"{clip[0]:.3f}"]
    args += [
        "-i",
        src,
        "-vn",  # never carry video/cover-art streams
        "-map_metadata",
        "-1",  # analysis master carries no source metadata
        "-c:a",
        "pcm_s16le",
        "-ar",
        str(sample_rate),
        "-ac",
        str(channels),
    ]
    if clip:
        args += ["-to", f"{max(0.0, clip[1] - clip[0]):.3f}"]
    args += [dst_path]
    result = _run_ffmpeg(args)
    if result.returncode != 0:
        tail = redact_signed_urls((result.stderr or "")[-2000:])
        raise RuntimeError(f"ffmpeg normalize failed (exit {result.returncode}): {tail}")
    return parse_duration_seconds(result.stderr)


#: Bytes before the PCM data in the canonical 44-byte WAV header ffmpeg writes.
_WAV_HEADER_BYTES = 44


def measure_wav_duration_seconds(path: str, *, sample_rate: int, channels: int) -> float | None:
    """The length of the PCM WAV this node wrote, measured from the file itself.

    ffmpeg's ``Duration:`` banner is the INPUT container's header, which can be wrong: the
    header of a test programme said 1960.607 s while the decoded audio ran 2562 s, and
    every downstream duration check then compared against audio that was not there. The
    written WAV holds exactly what was decoded, so its frame count is the real length.

    When the header cannot be parsed (``wave.Error``), the length falls back to the PCM byte
    count at the requested rate and channel count (16-bit samples). ``None`` when neither
    yields a positive length, so the caller can keep the banner value.
    """
    try:
        with wave.open(path, "rb") as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
        if rate > 0 and frames > 0:
            return round(frames / rate, 6)
    except (wave.Error, EOFError):
        pass
    except OSError:
        return None
    try:
        data_bytes = os.path.getsize(path) - _WAV_HEADER_BYTES
    except OSError:
        return None
    bytes_per_second = sample_rate * channels * 2
    if data_bytes <= 0 or bytes_per_second <= 0:
        return None
    return round(data_bytes / bytes_per_second, 6)


def _sha256_of(path: str) -> str:
    """SHA-256 of a file, streamed.

    This is what makes create-vs-version decidable. The Asset Service compares the incoming
    representation's content hash against the stored one to tell "same bytes, nothing to do"
    from "the bytes changed, this is a new version". Without a hash both look identical and
    every re-run either duplicates or silently overwrites.

    Streamed in chunks rather than read whole: an analysis master is ~21 MB for a 2-minute
    clip and scales with duration, so a full read would put a feature-length asset's audio
    in Lambda memory for no reason.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _wav_component(
    *,
    uri: str,
    bucket: str,
    key: str,
    sample_rate: int,
    channels: int,
    size_bytes: int,
    duration_seconds: float | None,
    profile: str,
    representation_id: str,
    content_hash: str,
) -> dict[str, Any]:
    """Build a ready-to-register managed component for one WAV output.

    ``representation_id`` is carried on the block so the registering node can be handed the
    SAME id that names the object key. Without it the producer and the registrar each mint
    their own, and they disagree — 26 live representations had a key naming a different id
    than the record.
    """
    technical: dict[str, Any] = {
        "mediaType": "audio",
        "format": "wav",
        "codec": "pcm_s16le",
        "sample_rate": sample_rate,
        "channels": channels,
        "size_bytes": size_bytes,
        "profile": profile,
    }
    if duration_seconds is not None:
        technical["duration_seconds"] = duration_seconds
    # On `technical` as well as on the component: `technical.sha256` is where
    # separation-collect already puts a stem's hash, so keeping one spelling means a reader
    # does not have to know which producer wrote the row.
    technical["sha256"] = content_hash
    return {
        "uri": uri,
        "bucket": bucket,
        "key": key,
        "origin": "managed",
        "representation_id": representation_id,
        "components": [
            {
                "kind": "audio",
                "format": "wav",
                # SHA-256 rather than the S3 default CRC64NVME: this hash is compared
                # across renders to decide whether a re-run is a new version, so it has to
                # be computed from the bytes this node produced rather than read back from
                # object storage.
                "contentHash": content_hash,
                "checksumAlgorithm": "SHA256",
                "locations": [derived_location(uri, bucket=bucket)],
            }
        ],
        "technical": technical,
    }


def _profile_name(sample_rate: int, channels: int) -> str:
    """Stable analysis-profile identifier, e.g. ``wav-44100-2ch``."""
    return f"wav-{sample_rate}-{channels}ch"


def _clean_ref(value: Any) -> str:
    """A config string, with an unresolved ``{{...}}`` literal read as absent."""
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    return "" if not text or "{{" in text else text


#: The purpose the ASR derivative is registered under, and the profile it declares.
#: Both spelled here (node packages do not carry the Asset Service layer).
ASR_PURPOSE = "analysis/speech"


def _reuse_existing_asr(
    ctx: NodeContext,
    *,
    asset_id: str,
    tenant_id: str,
    source_representation_id: str | None,
    log: Any,
) -> dict[str, Any] | None:
    """The existing ASR derivative as a ready-to-register component block, or ``None``.

    Same four checks as ``ensure-analysis-representation`` (one implementation, in
    the layer). On a hit the component is rebuilt from the catalog row in the exact
    shape :func:`_wav_component` emits, so downstream references
    (``asr_derivative.uri`` / ``.representation_id`` / ``.components``) read the
    same either way — and a downstream ``representation-register`` re-registering
    it gets ``reaffirmed`` rather than a duplicate.
    """
    asr_rep = rep_identity.role_representation_id(
        tenant_id, asset_id, rep_identity.ROLE_AUDIO_ASR_DERIVATIVE
    )
    asr_profile = _profile_name(ASR_SAMPLE_RATE, ASR_CHANNELS)
    try:
        reps = ctx.assets.list_representations(asset_id)
    except Exception as exc:  # noqa: BLE001 — reuse is an optimisation; the decode still works
        log.warning(
            "audio-normalize: could not read the asset's representations; producing",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return None
    rep, reason = rep_reuse.match_existing_representation(
        reps,
        representation_id=asr_rep,
        purpose=ASR_PURPOSE,
        profile=asr_profile,
        source_representation_id=source_representation_id or "",
    )
    if rep is None:
        log.info(
            "AUDIO_NORMALIZE_PRODUCE",
            extra={
                "journal_event": "AUDIO_NORMALIZE_PRODUCE",
                "asset_id": asset_id,
                "representation_id": asr_rep,
                "reason": reason,
                "correlation_id": ctx.correlation_id,
            },
        )
        return None

    uri, component, _location = rep_reuse.primary_s3_location(rep)
    bucket, key = _parse_s3_uri(uri)
    technical = rep.get("technical") if isinstance(rep.get("technical"), dict) else {}
    content_hash = str(
        rep_reuse.rep_field(component, "contentHash", "content_hash")
        or technical.get("sha256")
        or ""
    )
    duration = rep_reuse.rep_field(technical, "durationSeconds", "duration_seconds")
    size = rep_reuse.rep_field(rep, "sizeBytes", "size_bytes")
    block = _wav_component(
        uri=uri,
        bucket=bucket,
        key=key,
        sample_rate=ASR_SAMPLE_RATE,
        channels=ASR_CHANNELS,
        size_bytes=int(size or 0),
        duration_seconds=float(duration) if duration is not None else None,
        profile=asr_profile,
        representation_id=asr_rep,
        content_hash=content_hash,
    )
    log.info(
        "AUDIO_NORMALIZE_REUSED",
        extra={
            "journal_event": "AUDIO_NORMALIZE_REUSED",
            "asset_id": asset_id,
            "representation_id": asr_rep,
            "uri": uri,
            "version_id": rep.get("currentVersionId") or rep.get("versionId"),
            "correlation_id": ctx.correlation_id,
        },
    )
    analysis_profile: dict[str, Any] = {
        "profile": asr_profile,
        "sample_rate": ASR_SAMPLE_RATE,
        "channels": ASR_CHANNELS,
        "codec": "pcm_s16le",
    }
    if duration is not None:
        analysis_profile["duration_seconds"] = float(duration)
    return {"component": block, "analysis_profile": analysis_profile}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Produce + persist the canonical WAV analysis master (and optionally a
    16 kHz mono ASR derivative).

    Returns:
        NodeOutput whose ``data`` carries ``normalized`` and (optionally)
        ``asr_derivative`` managed components (ready for
        representation-register), an ``analysis_profile`` fact block, plus
        ``asset_id`` and the forwarded ``source_uri``.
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

    source_uri, source_representation_id = resolve_source_uri(
        config, data, asset_id, tenant_id, assets=ctx.assets
    )
    # An explicit source identity (normally the presign step's representation_id)
    # wins over whatever the resolver reported: it names the bytes `source_uri`
    # actually points at, which the resolver cannot know when the URI came from
    # config or the upstream payload.
    explicit_source_rep = _clean_ref(config.get("source_representation_id"))
    if explicit_source_rep:
        source_representation_id = explicit_source_rep
    src_bucket, src_key = _parse_s3_uri(source_uri)

    sample_rate = int(config.get("sample_rate") or DEFAULT_SAMPLE_RATE)
    channels = int(config.get("channels") or DEFAULT_CHANNELS)
    emit_asr = bool(config.get("emit_asr_derivative", False))
    # Default true keeps 1.0.0's behaviour. Off, the master is still decoded (it is
    # the intermediate the ASR derivative is made from) but never published.
    emit_master = bool(config.get("emit_analysis_master", True))
    if not emit_master and not emit_asr:
        raise ValueError(
            "audio-normalize: emit_analysis_master is off and emit_asr_derivative is off — "
            "nothing would be published. Enable at least one output."
        )

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    profile = _profile_name(sample_rate, channels)

    # In-line reuse (1.1.0). When the run wants ONLY the ASR derivative and one already
    # exists for this asset — same deterministic id, purpose, profile and (when known)
    # source lineage — hand it back without decoding the master. This is what makes a
    # re-run, and every other speech pipeline on the same asset, skip the multi-GB
    # read, with no branch node and no fan-in for the graph to author.
    reuse_existing = bool(config.get("reuse_existing_asr", True))
    if reuse_existing and emit_asr and not emit_master and ctx.assets is not None:
        reused = _reuse_existing_asr(
            ctx,
            asset_id=asset_id,
            tenant_id=tenant_id,
            source_representation_id=source_representation_id,
            log=log,
        )
        if reused is not None:
            return NodeOutput(
                data={
                    "asset_id": asset_id,
                    "source_uri": source_uri,
                    "source_representation_id": source_representation_id,
                    "normalized": None,
                    "asr_derivative": reused["component"],
                    "analysis_profile": reused["analysis_profile"],
                    "reused": True,
                    "partial": {"used": False, "mark_in_out": [0, 0], "offset_seconds": 0.0},
                }
            )

    log.info(
        "audio-normalize: decoding to canonical WAV (streamed source)",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "input_mode": "stream",
            "sample_rate": sample_rate,
            "channels": channels,
            "profile": profile,
            "emit_asr_derivative": emit_asr,
            "emit_analysis_master": emit_master,
            "source_representation_id": source_representation_id,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    with (
        tempfile.TemporaryDirectory(prefix="audio-normalize-") as workdir,
        # Read the source over the loopback range proxy — the bytes never land
        # on /tmp; only the bounded WAV outputs do. See S3RangeProxy for why a
        # presigned URL cannot work in this runtime.
        S3RangeProxy(ctx.s3.client, src_bucket, src_key) as source_url,
    ):
        # Skip — not fail — when the source has no audio stream. This node
        # runs in mixed audio+video pipelines; silent clips and screen
        # recordings are normal content. Emitting ``normalized: null`` makes
        # downstream registration and analysis no-op.
        has_audio, probed_duration = probe_source(source_url, remote=True)
        if not has_audio:
            log.info(
                "AUDIO_NORMALIZE_SKIPPED",
                extra={
                    "journal_event": "AUDIO_NORMALIZE_SKIPPED",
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
                    "source_representation_id": source_representation_id,
                    "normalized": None,
                    "asr_derivative": None,
                    "analysis_profile": None,
                    "skipped": {
                        "reason": "no_audio_stream",
                        "detail": (
                            "Source contains no audio stream; no analysis "
                            "master was produced and downstream registration/"
                            "analysis is a no-op."
                        ),
                    },
                }
            )

        # m2cv6's `use_partial` / `mark_in_out`. Resolved BEFORE the transcode because the
        # transcode is what applies it, and validated against the PROBED duration.
        use_partial, mark_in_out = resolve_mark_in_out(
            bool(config.get("usePartial", False)),
            config.get("markInOut") or [0, 0],
            probed_duration,
        )
        clip = mark_in_out if use_partial else None

        # 1. Decode/resample the source to the canonical analysis master.
        master_path = os.path.join(workdir, "normalized.wav")
        banner_duration = _transcode_to_wav(
            source_url,
            master_path,
            sample_rate=sample_rate,
            channels=channels,
            remote=True,
            clip=clip,
        )
        # ffmpeg's banner reports the SOURCE container's header: after a clip that is not
        # the master's length, and on a container with a short header it is not even the
        # source's. The written WAV is measured instead; the banner (or the clip length) is
        # only the fallback for a file that cannot be measured.
        measured_duration = measure_wav_duration_seconds(
            master_path, sample_rate=sample_rate, channels=channels
        )
        if measured_duration is not None:
            duration_seconds = measured_duration
        elif use_partial:
            duration_seconds = round(mark_in_out[1] - mark_in_out[0], 6)
        else:
            duration_seconds = banner_duration
        if (
            measured_duration is not None
            and banner_duration is not None
            and abs(measured_duration - banner_duration) > 1.0
        ):
            log.info(
                "AUDIO_NORMALIZE_DURATION_CORRECTED",
                extra={
                    "journal_event": "AUDIO_NORMALIZE_DURATION_CORRECTED",
                    "asset_id": asset_id,
                    "banner_duration_seconds": banner_duration,
                    "measured_duration_seconds": measured_duration,
                    "partial": use_partial,
                    "correlation_id": ctx.correlation_id,
                },
            )
        master_size = os.path.getsize(master_path)
        # Hashed here, beside the size, because the temp directory is gone by the
        # time the component blocks are assembled below.
        master_hash = _sha256_of(master_path)

        # 2. Optional ASR derivative — from the LOCAL master, not the source,
        #    so the (possibly multi-GB, remote) source is decoded exactly once.
        asr_path: str | None = None
        asr_size = 0
        if emit_asr:
            asr_path = os.path.join(workdir, "asr-16k-mono.wav")
            _transcode_to_wav(
                master_path,
                asr_path,
                sample_rate=ASR_SAMPLE_RATE,
                channels=ASR_CHANNELS,
                remote=False,
            )
            asr_size = os.path.getsize(asr_path)
            asr_hash = _sha256_of(asr_path)
            asr_duration = (
                measure_wav_duration_seconds(
                    asr_path, sample_rate=ASR_SAMPLE_RATE, channels=ASR_CHANNELS
                )
                or duration_seconds
            )

        # 3. Publish through the sanctioned stage-then-copy path (staged in
        #    the step folder for evidence, server-side copied to Derived).
        # Identity-addressed on (asset, role): "the analysis master for this asset" is ONE
        # representation for the asset's life, so a re-render supersedes it rather than
        # adding a twenty-second copy. uuid4 here is what produced 21 of them.
        master_rep = rep_identity.role_representation_id(
            tenant_id, asset_id, rep_identity.ROLE_AUDIO_ANALYSIS_MASTER
        )
        master_key = _derived_key(tenant_id, asset_id, master_rep, "normalized.wav", master_hash)
        master_uri: str | None = None
        if emit_master:
            master_uri = ctx.s3.publish_managed_file(
                instance_id=ctx.instance_id,
                name="normalized.wav",
                path=master_path,
                content_type="audio/wav",
                destination_uri=f"s3://{derived_bucket}/{master_key}",
            )

        asr_component: dict[str, Any] | None = None
        if emit_asr and asr_path is not None:
            asr_rep = rep_identity.role_representation_id(
                tenant_id, asset_id, rep_identity.ROLE_AUDIO_ASR_DERIVATIVE
            )
            asr_key = _derived_key(tenant_id, asset_id, asr_rep, "asr-16k-mono.wav", asr_hash)
            asr_uri = ctx.s3.publish_managed_file(
                instance_id=ctx.instance_id,
                name="asr-16k-mono.wav",
                path=asr_path,
                content_type="audio/wav",
                destination_uri=f"s3://{derived_bucket}/{asr_key}",
            )
            asr_component = _wav_component(
                uri=asr_uri,
                bucket=derived_bucket,
                key=asr_key,
                sample_rate=ASR_SAMPLE_RATE,
                channels=ASR_CHANNELS,
                size_bytes=asr_size,
                duration_seconds=asr_duration,
                profile=_profile_name(ASR_SAMPLE_RATE, ASR_CHANNELS),
                representation_id=asr_rep,
                content_hash=asr_hash,
            )

    normalized_component: dict[str, Any] | None = None
    if master_uri is not None:
        normalized_component = _wav_component(
            uri=master_uri,
            bucket=derived_bucket,
            key=master_key,
            sample_rate=sample_rate,
            channels=channels,
            size_bytes=master_size,
            duration_seconds=duration_seconds,
            profile=profile,
            representation_id=master_rep,
            content_hash=master_hash,
        )

    analysis_profile: dict[str, Any] = {
        "profile": profile,
        "sample_rate": sample_rate,
        "channels": channels,
        "codec": "pcm_s16le",
    }
    if duration_seconds is not None:
        analysis_profile["duration_seconds"] = duration_seconds

    log.info(
        "AUDIO_NORMALIZE_COMPLETED",
        extra={
            "journal_event": "AUDIO_NORMALIZE_COMPLETED",
            "asset_id": asset_id,
            "normalized_uri": master_uri,
            "analysis_master_published": master_uri is not None,
            "duration_seconds": duration_seconds,
            "input_mode": "stream",
            "normalized_size_bytes": master_size,
            "asr_derivative": bool(asr_component),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI for composability in linear chains.
            "source_uri": source_uri,
            # The representation the bytes came from, when the source was resolved
            # through the Asset Service. Feeds representation-register's
            # derivedFromRepresentationId so lineage is exact; None when the bytes
            # were named by config or the upstream payload.
            "source_representation_id": source_representation_id,
            # null when emit_analysis_master is off: downstream registration of the
            # master then skips (no components) rather than registering nothing.
            "normalized": normalized_component,
            "asr_derivative": asr_component,
            "analysis_profile": analysis_profile,
            # False here; True only on the in-line reuse path above.
            "reused": False,
            # THE CLIP, published so a consumer can rebase. m2cv6 does not rebase either:
            # the clip's timeline becomes the pipeline's, so every downstream time — cues,
            # words, speaker segments — is relative to `mark_in`, and this offset is the
            # only way back to asset time. Always present, `[0, 0]` when the whole asset
            # was processed, so a reader never has to distinguish absent from zero.
            "partial": {
                "used": use_partial,
                "mark_in_out": mark_in_out,
                "offset_seconds": mark_in_out[0] if use_partial else 0.0,
            },
        }
    )
