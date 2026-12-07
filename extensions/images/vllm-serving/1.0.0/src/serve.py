"""Serve a staged text-generation bundle with vLLM on SageMaker async (vllm-async).

The container runs two processes:

* vLLM's OpenAI server on ``127.0.0.1:8081``, started only after the bundle in
  ``/opt/ml/model`` matches ``MEDIALAKE_BUNDLE_DIGEST``. It reads the local directory
  with the Hub offline and never with ``--trust-remote-code``: vetting refused any repository
  that declares ``auto_map``, and this refuses any staged Python file as well.
* This proxy on ``0.0.0.0:8080``, the port SageMaker calls. ``GET /ping`` answers 200 once vLLM
  reports healthy. ``POST /invocations`` takes one chat request, keeps only the reviewed fields
  (:data:`ALLOWED_FIELDS`), bounds them, forwards it to ``/v1/chat/completions`` and returns
  vLLM's answer with a ``medialake`` block: the engine's wall time for the request
  (``computeSeconds``, what the job is priced on) and the bundle digest.

SageMaker async writes the response to the endpoint's output path; the Models Service's
``vllm-async`` adapter reads exactly this shape.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("vllm-serving")

MODEL_DIR = pathlib.Path(os.environ.get("MEDIALAKE_MODEL_DIR", "/opt/ml/model"))
ENGINE_PORT = 8081
ENGINE = f"http://127.0.0.1:{ENGINE_PORT}"
SERVED_NAME = "model"
MAX_BODY_BYTES = 2 * 1024 * 1024
#: The longest context the engine is started with; the request's own bound is below it.
MAX_MODEL_LEN = int(os.environ.get("MEDIALAKE_MAX_MODEL_LEN", "16384"))
MAX_OUTPUT_TOKENS = int(os.environ.get("MEDIALAKE_MAX_OUTPUT_TOKENS", "4096"))
#: Must stay below the endpoint's invocation timeout so a slow request is answered, not cut.
ENGINE_TIMEOUT_SECONDS = int(os.environ.get("MEDIALAKE_ENGINE_TIMEOUT_SECONDS", "840"))

ALLOWED_FIELDS = frozenset({"messages", "max_tokens", "temperature", "top_p", "stop", "seed"})
ROLES = frozenset({"system", "user", "assistant"})


class RequestError(ValueError):
    """The request's own fault: answered 400 and never sent to the engine."""


# ── Bundle ──────────────────────────────────────────────────────────────────


def check_model_dir(model_dir: pathlib.Path, verified: list[str]) -> None:
    """Refuse a staged file the manifest does not list, and any Python file at all."""
    listed = set(verified)
    for path in sorted(p for p in model_dir.rglob("*") if p.is_file() or p.is_symlink()):
        rel = path.relative_to(model_dir).as_posix()
        if rel == "_bundle.json":
            continue
        if path.is_symlink():
            raise RuntimeError(f"{rel} is a symbolic link")
        if rel.endswith(".py"):
            raise RuntimeError(f"{rel} is a Python file")
        if rel not in listed:
            raise RuntimeError(f"{rel} is not in the bundle manifest")


# ── Requests ────────────────────────────────────────────────────────────────


def parse_request(body: bytes) -> dict[str, Any]:
    """The engine request: the reviewed fields only, each bounded."""
    if len(body) > MAX_BODY_BYTES:
        raise RequestError(f"the request exceeds {MAX_BODY_BYTES} bytes")
    try:
        doc = json.loads(body or b"")
    except ValueError as exc:
        raise RequestError("the request is not JSON") from exc
    if not isinstance(doc, dict):
        raise RequestError("the request is not a JSON object")
    unknown = sorted(set(doc) - ALLOWED_FIELDS)
    if unknown:
        raise RequestError(f"unsupported fields {unknown}; allowed: {sorted(ALLOWED_FIELDS)}")
    messages = doc.get("messages")
    if not isinstance(messages, list) or not messages:
        raise RequestError("messages must be a non-empty list")
    clean: list[dict[str, str]] = []
    for i, m in enumerate(messages):
        if not isinstance(m, dict) or set(m) - {"role", "content"}:
            raise RequestError(f"messages[{i}] must be {{role, content}}")
        if m.get("role") not in ROLES or not isinstance(m.get("content"), str):
            raise RequestError(f"messages[{i}] needs a role in {sorted(ROLES)} and text content")
        clean.append({"role": m["role"], "content": m["content"]})
    out: dict[str, Any] = {"model": SERVED_NAME, "messages": clean, "stream": False}
    max_tokens = doc.get("max_tokens", 1024)
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int):
        raise RequestError("max_tokens must be an integer")
    out["max_tokens"] = max(1, min(max_tokens, MAX_OUTPUT_TOKENS))
    for name, low, high in (("temperature", 0.0, 2.0), ("top_p", 0.0, 1.0)):
        if name in doc:
            v = doc[name]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high:
                raise RequestError(f"{name} must be a number in [{low}, {high}]")
            out[name] = float(v)
    if "seed" in doc:
        if isinstance(doc["seed"], bool) or not isinstance(doc["seed"], int):
            raise RequestError("seed must be an integer")
        out["seed"] = doc["seed"]
    if "stop" in doc:
        stop = doc["stop"]
        if isinstance(stop, str):
            stop = [stop]
        if (
            not isinstance(stop, list)
            or len(stop) > 4
            or not all(isinstance(s, str) and 0 < len(s) <= 64 for s in stop)
        ):
            raise RequestError("stop must be up to 4 strings of at most 64 characters")
        out["stop"] = stop
    return out


def _engine(path: str, body: bytes | None = None, timeout: float = 5) -> tuple[int, bytes]:
    req = urllib.request.Request(
        ENGINE + path,
        data=body,
        method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - loopback only
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def handle_invocation(body: bytes) -> tuple[int, dict[str, Any]]:
    try:
        request = parse_request(body)
    except RequestError as exc:
        return 400, {"error": {"code": "REQUEST_INVALID", "message": str(exc)}}
    started = time.monotonic()
    status, raw = _engine(
        "/v1/chat/completions", json.dumps(request).encode(), timeout=ENGINE_TIMEOUT_SECONDS
    )
    compute_seconds = round(time.monotonic() - started, 3)
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = {"error": {"message": raw[:500].decode("utf-8", "replace")}}
    if status != 200 or not isinstance(answer, dict):
        log.warning("engine answered %s", status)
        return (400 if status in (400, 422) else 502), {
            "error": {
                "code": "ENGINE_REFUSED" if status in (400, 422) else "ENGINE_FAILED",
                "status": status,
                "message": str((answer.get("error") or {}).get("message", answer))[:500]
                if isinstance(answer, dict)
                else "",
            }
        }
    answer["medialake"] = {
        "computeSeconds": compute_seconds,
        "bundleDigest": os.environ.get("MEDIALAKE_BUNDLE_DIGEST", ""),
    }
    return 200, answer


# ── HTTP ────────────────────────────────────────────────────────────────────


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        log.debug(fmt, *args)

    def _respond(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/ping":
            self._respond(404, {"error": "not found"})
            return
        try:
            status, _ = _engine("/health", timeout=2)
        except OSError:
            status = 503
        ready = status == 200
        self._respond(200 if ready else 503, {"status": "ok" if ready else "starting"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/invocations":
            self._respond(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self._respond(413, {"error": {"code": "REQUEST_INVALID", "message": "too large"}})
            return
        status, payload = handle_invocation(self.rfile.read(length))
        self._respond(status, payload)


def engine_command() -> list[str]:
    return [
        sys.executable,
        "-m",
        "vllm.entrypoints.openai.api_server",
        "--host",
        "127.0.0.1",
        "--port",
        str(ENGINE_PORT),
        "--model",
        str(MODEL_DIR),
        "--served-model-name",
        SERVED_NAME,
        "--max-model-len",
        str(MAX_MODEL_LEN),
        "--gpu-memory-utilization",
        os.environ.get("MEDIALAKE_GPU_MEMORY_UTILIZATION", "0.90"),
    ]


def main() -> None:
    sys.path.insert(0, str(pathlib.Path(__file__).parent))
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    try:
        verified = model_bundle.verify_from_env(MODEL_DIR)
        check_model_dir(MODEL_DIR, verified)
    except Exception as exc:  # noqa: BLE001 - any failure means: do not serve
        log.error("medialake: refusing to serve: %s", exc)
        sys.exit(1)
    log.info("medialake: bundle verified (%d files)", len(verified))

    engine = subprocess.Popen(engine_command())  # noqa: S603 - fixed argv

    def stop(*_: Any) -> None:
        engine.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)

    def watch() -> None:
        code = engine.wait()
        log.error("vLLM exited with %s", code)
        os._exit(1)  # SageMaker replaces a failed container

    threading.Thread(target=watch, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
