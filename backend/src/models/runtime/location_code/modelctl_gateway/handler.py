"""The runtime-model location gateway.

``{prefix}-{env}-modelctl-gateway`` in the location. Home's Models Service invokes it directly with
``lambda:InvokeFunction`` (its resource policy admits only that exact role; there is no Function
URL). It runs in the location's isolated subnets and reaches only S3 (gateway endpoint) and the
SageMaker runtime (interface endpoint). Operations:

* ``ping``: who answers (the health probe and the gates use it).
* ``submit`` ``{endpointName, inferenceId, inputKey, body, invocationTimeoutSeconds}``: stage the
  request JSON under this location's ``modelctl-io`` ``models-io/`` prefix (KMS, the 7-day TTL
  tag) and start ``InvokeEndpointAsync``. Returns SageMaker's output and failure locations.
* ``status`` ``{outputLocation, failureLocation}``: the two objects' text, or ``null`` while absent.
* ``fetch`` ``{uri, maxBytes}``: one object under ``models-io/`` as base64 (at most 4.5 MB, inside
  Lambda's 6 MB response), so home copies a result into its own storage.

Every key must be under ``models-io/`` in this location's I/O bucket, and every endpoint must be a
``{prefix}-{env}-model-*`` runtime endpoint; anything else is refused. Errors are returned as
``{"ok": false, "error": {code, message, acceptance?}}``, never raised.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from typing import Any

import boto3
from botocore.exceptions import ClientError

LOGGER = logging.getLogger("modelctl_gateway")
LOGGER.setLevel(logging.INFO)

IO_PREFIX = "models-io/"
MAX_FETCH_BYTES = 4_500_000
TTL_TAGGING = "medialake%3Attl=7d"
_INFERENCE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_S3_URI = re.compile(r"^s3://([^/]+)/(.+)$")
_THROTTLED = {"ThrottlingException", "TooManyRequestsException", "ServiceUnavailable"}


class GatewayError(Exception):
    def __init__(self, code: str, message: str, acceptance: str | None = None) -> None:
        super().__init__(message)
        self.code, self.acceptance = code, acceptance


class Gateway:
    def __init__(self, env: dict[str, str], clients: Any = None) -> None:
        self.bucket = env.get("IO_BUCKET", "")
        self.key_arn = env.get("IO_KEY_ARN", "")
        self.endpoint_prefix = env.get("RUNTIME_ENDPOINT_PREFIX", "")
        get = clients or (lambda name: boto3.client(name))
        self.s3, self.runtime = get("s3"), get("sagemaker-runtime")

    def _key(self, value: Any) -> str:
        key = str(value or "")
        if not key.startswith(IO_PREFIX) or ".." in key.split("/"):
            raise GatewayError("INVALID_REQUEST", f"{key!r} is not under {IO_PREFIX}")
        return key

    def _uri(self, value: Any) -> str:
        match = _S3_URI.fullmatch(str(value or ""))
        if not match or match.group(1) != self.bucket:
            raise GatewayError("INVALID_REQUEST", f"{value!r} is not in {self.bucket}")
        return self._key(match.group(2))

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        endpoint = str(body.get("endpointName") or "")
        if not self.endpoint_prefix or not endpoint.startswith(self.endpoint_prefix):
            raise GatewayError("INVALID_REQUEST", f"{endpoint!r} is not a runtime endpoint")
        inference_id = str(body.get("inferenceId") or "")
        if not _INFERENCE_ID.fullmatch(inference_id):
            raise GatewayError("INVALID_REQUEST", "inferenceId is malformed")
        key = self._key(body.get("inputKey"))
        timeout = int(body.get("invocationTimeoutSeconds") or 0)
        if not 1 <= timeout <= 3600:
            raise GatewayError("INVALID_REQUEST", "invocationTimeoutSeconds is 1..3600")
        try:
            self.s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=json.dumps(body.get("body")).encode("utf-8"),
                ContentType="application/json",
                ServerSideEncryption="aws:kms",
                SSEKMSKeyId=self.key_arn,
                Tagging=TTL_TAGGING,
            )
        except ClientError as exc:
            raise GatewayError("STAGING_FAILED", str(exc), "not_accepted") from exc
        try:
            out = self.runtime.invoke_endpoint_async(
                EndpointName=endpoint,
                ContentType="application/json",
                Accept="application/json",
                InputLocation=f"s3://{self.bucket}/{key}",
                InferenceId=inference_id,
                InvocationTimeoutSeconds=timeout,
            )
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            acceptance = (
                "not_accepted" if code in _THROTTLED or code == "ValidationError" else "unknown"
            )
            raise GatewayError(code, str(exc), acceptance) from exc
        return {
            "inferenceId": inference_id,
            "outputLocation": out.get("OutputLocation"),
            "failureLocation": out.get("FailureLocation"),
        }

    def _read(self, key: str, limit: int) -> bytes | None:
        try:
            got = self.s3.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404", "NotFound"):
                return None
            raise
        if int(got.get("ContentLength") or 0) > limit:
            raise GatewayError("TOO_LARGE", f"{key} is over {limit} bytes")
        return got["Body"].read()

    def status(self, body: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in ("failureLocation", "outputLocation"):
            raw = self._read(self._uri(body.get(name)), 1_000_000) if body.get(name) else None
            out[name.removesuffix("Location")] = (
                None if raw is None else raw.decode("utf-8", "replace")
            )
        return out

    def fetch(self, body: dict[str, Any]) -> dict[str, Any]:
        limit = min(int(body.get("maxBytes") or MAX_FETCH_BYTES), MAX_FETCH_BYTES)
        raw = self._read(self._uri(body.get("uri")), limit)
        if raw is None:
            raise GatewayError("NOT_FOUND", str(body.get("uri")))
        return {"size": len(raw), "base64": base64.b64encode(raw).decode("ascii")}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    op = event.get("op") if isinstance(event, dict) else None
    LOGGER.info(json.dumps({"op": op}))
    if op == "ping":
        arn = context.invoked_function_arn.split(":")
        return {
            "ok": True,
            "locationId": os.environ.get("LOCATION_ID", ""),
            "accountId": arn[4],
            "region": arn[3],
        }
    if op not in ("submit", "status", "fetch"):
        return {"ok": False, "error": {"code": "NOT_AVAILABLE", "message": str(op)}}
    gateway = Gateway(dict(os.environ))
    try:
        return {"ok": True, "result": getattr(gateway, str(op))(event)}
    except GatewayError as exc:
        error: dict[str, Any] = {"code": exc.code, "message": str(exc)[:2000]}
        if exc.acceptance:
            error["acceptance"] = exc.acceptance
        return {"ok": False, "error": error}
    except ClientError as exc:
        return {
            "ok": False,
            "error": {"code": exc.response["Error"]["Code"], "message": str(exc)[:2000]},
        }
