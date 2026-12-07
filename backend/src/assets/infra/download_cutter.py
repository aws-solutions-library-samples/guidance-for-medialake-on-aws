"""``CutterPort``: stills and crops with ffmpeg, page ranges with pypdf.

Runs in the download cutter Lambda, which carries the ``ffmpeg-python`` layer
(imageio-ffmpeg's static binary). That build cannot resolve host names inside the
Lambda container (static glibc, no NSS), so ffmpeg reads the source through a loopback
HTTP server that forwards ranged GETs to S3 with boto3 (the same approach the
``audio-proxy`` and ``audio-normalize`` nodes use). The source never lands on ``/tmp``
for a frame; a PDF is read whole (pypdf needs random access) and is bounded by the
function's ephemeral storage.
"""

from __future__ import annotations

import http.server
import os
import subprocess
import tempfile
import threading
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from domain.download_ports import CutError
from domain.download_render import RenderKind, ffmpeg_args, spec_kind

#: S3 errors that will not go away on a retry.
_PERMANENT_S3 = frozenset(
    {"AccessDenied", "NoSuchKey", "NoSuchBucket", "InvalidObjectState", "403", "404"}
)
#: Wall-clock bound for one ffmpeg run, under the function timeout.
FFMPEG_TIMEOUT_SECONDS = 600


class _TransientCut(CutError):
    permanent = False
    code = "CUT_RETRY"


def _s3_error(exc: ClientError) -> CutError:
    # HEAD answers have no body, so their code is the bare HTTP status.
    code = exc.response.get("Error", {}).get("Code", "")
    if code in _PERMANENT_S3:
        return CutError(f"the source could not be read ({code})")
    return _TransientCut(f"the source read failed ({code or 'error'})")


class _RangeProxy:
    """Loopback HTTP server serving ONE S3 object, ranged, to ffmpeg."""

    def __init__(self, s3: Any, bucket: str, key: str) -> None:
        self._s3, self._bucket, self._key = s3, bucket, key
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        s3, bucket, key = self._s3, self._bucket, self._key

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def do_HEAD(self) -> None:  # noqa: N802
                try:
                    head = s3.head_object(Bucket=bucket, Key=key)
                except Exception:  # noqa: BLE001 — a plain 404 for ffmpeg
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(head["ContentLength"]))
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                rng = self.headers.get("Range")
                kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
                if rng:
                    kwargs["Range"] = rng
                try:
                    obj = s3.get_object(**kwargs)
                except Exception:  # noqa: BLE001 — invalid range or missing object
                    self.send_error(416 if rng else 404)
                    return
                try:
                    if rng:
                        self.send_response(206)
                        self.send_header("Content-Range", obj["ContentRange"])
                    else:
                        self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(obj["ContentLength"]))
                    self.end_headers()
                    body = obj["Body"]
                    while chunk := body.read(1 << 20):
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # ffmpeg hangs up after every seek
                finally:
                    obj["Body"].close()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}/source"

    def __exit__(self, *exc: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


def _ffmpeg_exe() -> str:
    import imageio_ffmpeg  # the ffmpeg-python layer

    return imageio_ffmpeg.get_ffmpeg_exe()


class DownloadCutter:
    def __init__(self, *, s3: Any = None, ffmpeg: str | None = None) -> None:
        self._s3 = s3
        self._ffmpeg = ffmpeg

    def _client(self) -> Any:
        if self._s3 is None:
            self._s3 = boto3.client(
                "s3", config=Config(retries={"max_attempts": 8, "mode": "adaptive"})
            )
        return self._s3

    def cut(
        self,
        spec: dict,
        *,
        source_bucket: str,
        source_key: str,
        output_bucket: str,
        output_key: str,
        content_type: str,
    ) -> None:
        kind = spec_kind(spec)
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None) as work:
            out = os.path.join(work, "out")
            if kind is RenderKind.PAGES:
                self._pages(spec, source_bucket, source_key, work, out)
            elif kind in (RenderKind.STILL, RenderKind.CROP):
                self._frame(spec, source_bucket, source_key, out)
            else:
                raise CutError(f"the cutter does not make {kind.value} segments")
            try:
                self._client().upload_file(
                    out, output_bucket, output_key, ExtraArgs={"ContentType": content_type}
                )
            except ClientError as exc:
                raise _TransientCut(f"the result could not be stored ({exc})") from exc

    def _frame(self, spec: dict, bucket: str, key: str, out: str) -> None:
        # Read S3 errors here, where they can be told apart: through the loopback proxy
        # every one of them would look to ffmpeg like a missing file.
        try:
            self._client().head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            raise _s3_error(exc) from exc
        ffmpeg = self._ffmpeg or _ffmpeg_exe()
        with _RangeProxy(self._client(), bucket, key) as url:
            try:
                result = subprocess.run(  # noqa: S603 — fixed binary, argument list
                    [ffmpeg, *ffmpeg_args(spec, url, out)],
                    capture_output=True,
                    text=True,
                    timeout=FFMPEG_TIMEOUT_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise CutError("the frame took too long to extract") from exc
        if result.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
            detail = (result.stderr or "").strip().splitlines()
            raise CutError(
                "ffmpeg could not read the frame" + (f": {detail[-1][:300]}" if detail else "")
            )

    def _pages(self, spec: dict, bucket: str, key: str, work: str, out: str) -> None:
        from pypdf import PdfReader, PdfWriter
        from pypdf.errors import PdfReadError

        source = os.path.join(work, "source.pdf")
        try:
            self._client().download_file(bucket, key, source)
        except ClientError as exc:
            raise _s3_error(exc) from exc
        try:
            reader = PdfReader(source)
            if reader.is_encrypted and not reader.decrypt(""):
                raise CutError("the PDF is password-protected")
            total = len(reader.pages)
            start, end = int(spec["page_start"]), int(spec["page_end"])
            if start > total:
                raise CutError(f"the document has {total} page(s); page {start} does not exist")
            writer = PdfWriter()
            for number in range(start, min(end, total) + 1):
                writer.add_page(reader.pages[number - 1])
            with open(out, "wb") as fh:
                writer.write(fh)
        except PdfReadError as exc:
            raise CutError(f"the PDF could not be read: {exc}") from exc
