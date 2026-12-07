"""Split Video pipeline node: cut a long video into parts a model can read.

Amazon Bedrock refuses a Pegasus request on any file longer than two hours, whatever
analysis window the request names: it measures the FILE ("The video is too long ...
Current duration is 7525.0 seconds"). A two-hour set therefore has to be analysed as
shorter files. This node makes them, and only when it has to:

* At or under ``splitAboveSeconds`` (default 7,200) the video is passed through as ONE
  part: same object, offset 0, nothing copied.
* Longer, it is cut into equal parts of at most ``maxPartSeconds`` (default 6,600),
  each but the first starting ``overlapSeconds`` (default 60) early so a song across a
  cut is seen whole by one part.

Cuts are stream copies (``ffmpeg -c copy``): no re-encode, so a part is exactly the
source's pictures and sound and takes seconds to write. A stream copy can only start on
a keyframe, so each part starts at the keyframe at or before its planned start, and the
part's ``offsetSec`` is that keyframe's time: a time ``t`` in the part is ``offsetSec +
t`` on the source. ``keepFromSec``/``keepToSec`` are the span each part is responsible
for, so a consumer merging the parts' results keeps a finding once (by its start) and
drops the copy the overlap produced.

The source is read through a loopback range proxy (the static ffmpeg in the image cannot
resolve hostnames inside Lambda), and each part is written to local storage, uploaded
under this node's artifacts, and deleted before the next is cut, so the disk holds one
part at a time.
"""

from __future__ import annotations

import logging
import math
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

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

logger = logging.getLogger(__name__)

#: Bedrock's ceiling for one Pegasus request, in seconds of FILE duration.
BEDROCK_MAX_FILE_SECONDS = 7200.0
#: How far below the ceiling a part stays: a stream copy starts up to one GOP early
#: (about 4 s on a MediaConvert proxy), and the container can round up.
CEILING_MARGIN_SECONDS = 30.0

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_TB_RE = re.compile(r"^#tb 0:\s*(\d+)/(\d+)", re.M)
_SIGNED_URL_RE = re.compile(r"(https?://[^\s'\"]+?)\?[^\s'\"]*")


# ---------------------------------------------------------------------------
# ffmpeg (indirected for testability)
# ---------------------------------------------------------------------------


def _load_ffmpeg_exe() -> str:
    """The bundled static ffmpeg. A function so tests can run without the binary."""
    import imageio_ffmpeg  # noqa: PLC0415

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


def _redact(text: str) -> str:
    return _SIGNED_URL_RE.sub(r"\1?<redacted>", text or "")


def parse_duration_seconds(stderr: str) -> float | None:
    """The input duration from ffmpeg's banner, if it printed one."""
    match = _DURATION_RE.search(stderr or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return round(int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3)


def parse_first_pts_seconds(framemd5: str) -> float | None:
    """Seconds of the first packet in a ``-f framemd5`` dump (``#tb`` + first data row)."""
    tb = _TB_RE.search(framemd5 or "")
    if not tb:
        return None
    num, den = int(tb.group(1)), int(tb.group(2))
    for line in (framemd5 or "").splitlines():
        if not line or line.startswith("#"):
            continue
        fields = [f.strip() for f in line.split(",")]
        if len(fields) >= 3:
            try:
                return round(int(fields[2]) * num / den, 3)
            except ValueError:
                return None
    return None


# ---------------------------------------------------------------------------
# Streamed source (loopback range proxy -> ffmpeg), as audio-normalize 1.1.1
# ---------------------------------------------------------------------------


class S3RangeProxy:
    """Loopback HTTP proxy that forwards ranged GETs for one S3 object through boto3."""

    def __init__(self, s3_client: Any, bucket: str, key: str) -> None:
        self._s3, self._bucket, self._key = s3_client, bucket, key
        self._server: Any = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        import http.server  # noqa: PLC0415

        s3, bucket, key = self._s3, self._bucket, self._key

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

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
                    pass  # ffmpeg closes mid-body after every seek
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
# Planning (pure)
# ---------------------------------------------------------------------------


def plan_parts(
    duration: float, *, split_above: float, max_part: float, overlap: float
) -> list[dict[str, float]]:
    """The parts to cut: ``[{plannedStartSec, endSec, keepFromSec, keepToSec}]``.

    One part covering everything when ``duration <= split_above``. Otherwise the fewest
    equal parts of at most ``max_part`` seconds; every part but the first starts
    ``overlap`` seconds before the span it keeps.
    """
    if duration <= split_above:
        return [
            {"plannedStartSec": 0.0, "endSec": duration, "keepFromSec": 0.0, "keepToSec": duration}
        ]
    count = math.ceil(duration / max_part)
    length = duration / count
    parts = []
    for i in range(count):
        keep_from = round(i * length, 3)
        keep_to = round(duration if i == count - 1 else (i + 1) * length, 3)
        parts.append(
            {
                "plannedStartSec": max(0.0, keep_from - (overlap if i else 0.0)),
                "endSec": keep_to,
                "keepFromSec": keep_from,
                "keepToSec": keep_to,
            }
        )
    return parts


def _number(config: dict[str, Any], key: str, default: float) -> float:
    raw = config.get(key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"split-video: '{key}' must be a number, got {raw!r}") from exc


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not isinstance(uri, str) or not uri.startswith("s3://") or "/" not in uri[5:]:
        raise NodeContractError(f"split-video: not an s3:// object URI: {uri!r}")
    bucket, key = uri[5:].split("/", 1)
    if not bucket or not key:
        raise NodeContractError(f"split-video: not an s3:// object URI: {uri!r}")
    return bucket, key


def _source_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The configured ``sourceUri``, else the upstream's ``output_location.uri`` / ``uri``."""
    explicit = str(config.get("sourceUri") or "").strip()
    if explicit:
        return explicit
    location = data.get("output_location") if isinstance(data.get("output_location"), dict) else {}
    for candidate in (location.get("uri"), data.get("uri"), data.get("s3_uri")):
        if isinstance(candidate, str) and candidate.startswith("s3://"):
            return candidate
    raise NodeContractError(
        "split-video: no video to split. Set 'sourceUri' (for example "
        "{{nodes.<transcode>.output.output_location.uri}}) or connect a node whose output "
        "names output_location.uri."
    )


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Pass a short video through as one part, or cut a long one into overlapping parts."""
    config = dict(ctx.config or {})
    data = inputs.data or {}

    split_above = _number(config, "splitAboveSeconds", BEDROCK_MAX_FILE_SECONDS)
    max_part = _number(config, "maxPartSeconds", 6600.0)
    overlap = _number(config, "overlapSeconds", 60.0)
    if not 60 <= max_part <= BEDROCK_MAX_FILE_SECONDS - CEILING_MARGIN_SECONDS - overlap:
        raise NodeContractError(
            "split-video: 'maxPartSeconds' plus 'overlapSeconds' must leave a part at least "
            f"{CEILING_MARGIN_SECONDS:.0f} s under Bedrock's {BEDROCK_MAX_FILE_SECONDS:.0f} s file "
            f"limit (got {max_part:.0f} + {overlap:.0f})"
        )
    if overlap < 0 or overlap >= max_part:
        raise NodeContractError(
            "split-video: 'overlapSeconds' must be at least 0 and below 'maxPartSeconds'"
        )

    uri = _source_uri(config, data)
    bucket, key = _parse_s3_uri(uri)
    s3 = ctx.s3.client
    ffmpeg = _load_ffmpeg_exe()

    with S3RangeProxy(s3, bucket, key) as source_url:
        duration = _number(config, "durationSeconds", 0.0) or None
        if duration is None:
            probe = _run_ffmpeg([ffmpeg, "-hide_banner", "-i", source_url])
            duration = parse_duration_seconds(probe.stderr)
        if not duration or duration <= 0:
            raise NodePermanentError(f"split-video: could not read the duration of {uri}")

        plan = plan_parts(duration, split_above=split_above, max_part=max_part, overlap=overlap)
        if len(plan) == 1:
            part = plan[0]
            return NodeOutput(
                data={
                    "source_uri": uri,
                    "duration_seconds": duration,
                    "split": False,
                    "part_count": 1,
                    "parts": [
                        {
                            "index": 0,
                            "uri": uri,
                            "bucket": bucket,
                            "key": key,
                            "offsetSec": 0.0,
                            "durationSec": duration,
                            "keepFromSec": part["keepFromSec"],
                            "keepToSec": part["keepToSec"],
                        }
                    ],
                }
            )

        parts: list[dict[str, Any]] = []
        stem = os.path.splitext(os.path.basename(key))[0]
        with tempfile.TemporaryDirectory(prefix="split-video-") as workdir:
            for index, planned in enumerate(plan):
                start = planned["plannedStartSec"]
                # Where a stream copy from `start` really begins: the keyframe at or before.
                first = _run_ffmpeg(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{start:.3f}",
                        "-i",
                        source_url,
                        "-map",
                        "0:v:0",
                        "-c",
                        "copy",
                        "-frames:v",
                        "1",
                        "-copyts",
                        "-f",
                        "framemd5",
                        "-",
                    ]
                )
                offset = parse_first_pts_seconds(first.stdout) if start > 0 else 0.0
                if offset is None:
                    raise NodePermanentError(
                        f"split-video: could not locate the keyframe before {start:.1f} s: "
                        f"{_redact(first.stderr)[-400:]}"
                    )
                length = planned["endSec"] - offset
                out_path = os.path.join(workdir, f"{stem}_part{index:02d}.mp4")
                cut = _run_ffmpeg(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{start:.3f}",
                        "-i",
                        source_url,
                        "-t",
                        f"{length:.3f}",
                        "-map",
                        "0:v:0",
                        "-map",
                        "0:a?",
                        "-c",
                        "copy",
                        "-avoid_negative_ts",
                        "make_zero",
                        "-movflags",
                        "+faststart",
                        "-y",
                        out_path,
                    ]
                )
                if cut.returncode != 0 or not os.path.exists(out_path):
                    raise NodePermanentError(
                        f"split-video: ffmpeg could not cut part {index}: {_redact(cut.stderr)[-600:]}"
                    )
                probe = _run_ffmpeg([ffmpeg, "-hide_banner", "-i", out_path])
                part_duration = parse_duration_seconds(probe.stderr) or length
                if part_duration > BEDROCK_MAX_FILE_SECONDS:
                    raise NodePermanentError(
                        f"split-video: part {index} came out {part_duration:.0f} s long, over the "
                        f"{BEDROCK_MAX_FILE_SECONDS:.0f} s limit; lower 'maxPartSeconds'"
                    )
                part_uri = ctx.s3.node_artifact_uri(ctx.instance_id, os.path.basename(out_path))
                part_bucket, part_key = _parse_s3_uri(part_uri)
                s3.upload_file(
                    out_path, part_bucket, part_key, ExtraArgs={"ContentType": "video/mp4"}
                )
                size = os.path.getsize(out_path)
                os.remove(out_path)
                (ctx.logger or logger).info(
                    "split-video: part written",
                    extra={
                        "index": index,
                        "offset_s": offset,
                        "duration_s": part_duration,
                        "bytes": size,
                    },
                )
                parts.append(
                    {
                        "index": index,
                        "uri": part_uri,
                        "bucket": part_bucket,
                        "key": part_key,
                        "offsetSec": offset,
                        "durationSec": part_duration,
                        "keepFromSec": planned["keepFromSec"],
                        "keepToSec": planned["keepToSec"],
                        "sizeBytes": size,
                    }
                )

    return NodeOutput(
        data={
            "source_uri": uri,
            "duration_seconds": duration,
            "split": True,
            "part_count": len(parts),
            "parts": parts,
        }
    )
