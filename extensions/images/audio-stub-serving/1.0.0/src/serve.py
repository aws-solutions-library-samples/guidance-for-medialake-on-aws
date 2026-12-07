"""Echo serving container for the audio-intelligence SageMaker path.

Implements the standard SageMaker container interface — ``GET /ping`` and
``POST /invocations`` on port 8080 — against the ``audio.model-request.v1``
contract:

* The request body is the contract JSON (SageMaker Async stages it to S3 and
  delivers the bytes to the container; serverless/realtime deliver them
  inline — the container sees the same body either way).
* The stub echoes the request into ``{output.resultPrefix}/result.json`` with
  a provenance block, exactly where a real model would write its result, so
  the job processor's collect path is exercised for real.
* The HTTP response is a small acknowledgement, not the result — matching the
  data-plane rule that results live in S3, never in invocation payloads.

stdlib HTTP server on purpose. The stub's job is to prove wiring, quotas and
the contract; a framework would only add surface that can drift.

"""

from __future__ import annotations

import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

import boto3

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("audio-stub-serving")

MODEL_ID = os.environ.get("AUDIO_MODEL_ID", "audio-stub-echo")
MODEL_VERSION = os.environ.get("AUDIO_MODEL_VERSION", "1.0.0")
PORT = 8080

_s3 = boto3.client("s3")


class ContractError(ValueError):
    """A request that does not carry the audio.model-request.v1 shape."""


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.strip("/"):
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    return parsed.netloc, parsed.path.lstrip("/")


def handle_invocation(body: bytes) -> dict[str, Any]:
    """Validate the contract, write result.json to the result prefix, ack.

    Returns the acknowledgement dict; raises :class:`ContractError` for a
    caller-shaped fault (surfaced as a 400, which SageMaker Async records in
    the failure location).
    """
    try:
        request = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ContractError(f"request body is not JSON: {exc}") from exc
    if not isinstance(request, dict):
        raise ContractError("request body must be a JSON object")

    output = request.get("output")
    if not isinstance(output, dict) or not isinstance(output.get("resultPrefix"), str):
        raise ContractError("request.output.resultPrefix (s3:// URI) is required")
    result_prefix: str = output["resultPrefix"].rstrip("/")
    bucket, key_prefix = _parse_s3_uri(result_prefix)

    regions = (request.get("input") or {}).get("regions") or []
    result = {
        "schema": "audio.stub-echo-result.v1",
        "provenance": {
            "modelId": MODEL_ID,
            "modelVersion": MODEL_VERSION,
            # The image digest is injected by the deployment when available;
            # absent in local runs.
            "imageDigest": os.environ.get("AUDIO_IMAGE_DIGEST", ""),
        },
        "summary": {
            "regionsProcessed": len(regions),
            "echo": True,
        },
        # The whole request minus nothing — the point of an echo is that the
        # collect side can assert exactly what the model was asked.
        "request": request,
    }

    result_key = f"{key_prefix}/result.json"
    _s3.put_object(
        Bucket=bucket,
        Key=result_key,
        Body=json.dumps(result).encode("utf-8"),
        ContentType="application/json",
    )
    logger.info("wrote echo result to s3://%s/%s", bucket, result_key)

    return {
        "jobId": request.get("jobId"),
        "status": "SUCCEEDED",
        "resultUri": f"s3://{bucket}/{result_key}",
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        logger.info(fmt, *args)

    def _respond(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 — stdlib naming
        if self.path == "/ping":
            # 200 = healthy. SageMaker only reads the status code.
            self._respond(200, {"status": "healthy"})
        else:
            self._respond(404, {"error": f"unknown path {self.path!r}"})

    def do_POST(self) -> None:  # noqa: N802 — stdlib naming
        if self.path != "/invocations":
            self._respond(404, {"error": f"unknown path {self.path!r}"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            self._respond(200, handle_invocation(body))
        except ContractError as exc:
            logger.warning("contract error: %s", exc)
            self._respond(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 — the serving loop must survive
            logger.exception("invocation failed")
            self._respond(500, {"error": str(exc)})


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), _Handler)  # noqa: S104 — container port
    logger.info("audio-stub-serving listening on :%d (model %s@%s)", PORT, MODEL_ID, MODEL_VERSION)
    server.serve_forever()


if __name__ == "__main__":
    main()
