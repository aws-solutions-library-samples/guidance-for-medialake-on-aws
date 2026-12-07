"""The tei-cpu-serving 1.1.0 proxy: SageMaker calls it on 8080, it calls TEI on 8081.

``POST /invocations`` forwards the body unchanged to TEI's ``/embed`` and answers::

    {"embeddings": [[...], ...], "medialake": {"computeSeconds": <float>}}

``computeSeconds`` is the wall time of TEI's request, the time the instance was busy with
this job; the Models Service prices the job on it at the instance's hourly rate. TEI's own
error status and body pass through. ``GET /ping`` is TEI's ``/health``.

Standard library only: the image adds Debian's ``python3`` and nothing else.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENGINE = os.environ.get("MEDIALAKE_TEI_URL", "http://127.0.0.1:8081")
MAX_BODY_BYTES = 6 * 1024 * 1024
TIMEOUT_SECONDS = float(os.environ.get("MEDIALAKE_ENGINE_TIMEOUT_SECONDS", "280"))


def call_engine(path: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(
        ENGINE + path,
        data=body,
        method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - loopback
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def invoke(body: bytes) -> tuple[int, bytes]:
    """TEI's embeddings with the time they took, or TEI's error as it answered it."""
    started = time.monotonic()
    status, raw = call_engine("/embed", body, TIMEOUT_SECONDS)
    seconds = round(time.monotonic() - started, 4)
    if status != 200:
        return status, raw
    try:
        vectors = json.loads(raw)
    except ValueError:
        return 502, json.dumps({"error": "TEI answered a body that is not JSON"}).encode()
    out = {"embeddings": vectors, "medialake": {"computeSeconds": seconds}}
    return 200, json.dumps(out, separators=(",", ":")).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:  # noqa: A003, ARG002 - quiet
        return

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/ping":
            self._send(404, b'{"error":"not found"}')
            return
        try:
            status, _ = call_engine("/health", None, 2)
        except OSError:
            status = 503
        self._send(200 if status == 200 else 503, b"{}")

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/invocations":
            self._send(404, b'{"error":"not found"}')
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self._send(413, b'{"error":"request too large"}')
            return
        status, body = invoke(self.rfile.read(length))
        self._send(status, body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()  # noqa: S104
