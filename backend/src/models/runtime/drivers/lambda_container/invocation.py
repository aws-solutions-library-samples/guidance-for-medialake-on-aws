"""The ``lambda-container`` invocation adapter over synchronous ``Invoke``.

Production consumers call the ``live`` alias through the Models Service transport
(``backend/src/models/infra/drivers/lambda-container.ts``) and use the answer inline.
This Python adapter is the driver's own contract, for the conformance suite and
operator tooling, and makes a synchronous call durable the only way it can: it records
the answer in S3 under the caller's ``output_prefix``.

* ``submit`` → ``accepted`` once the function answered and the answer is recorded at
  ``<output_prefix>/<id>.json`` (or, for a function error, ``<id>.error.json``);
  ``not_accepted`` (no handle) when Lambda refused before running — a 4xx such as an
  unknown function or alias, a throttle, a connection that was never made — or when the
  Deployment's routes are stopped; ``ambiguous`` (handle from the key) when the call may
  have run: a read timeout, a dropped connection or a 5xx.
* A replayed ``submit`` whose answer is already recorded returns the same handle without
  calling again. Lambda has no server-side de-duplication, so a replay after an
  ambiguous answer runs the function again.
* ``check`` is ``HeadObject`` on the answer (``succeeded``) and the error (``failed``).
  Neither is ``failed`` too: a synchronous call with no recorded answer lost it, and the
  caller resubmits with the same key.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from ..base import (
    DeploymentRecord,
    InvocationAdapter,
    InvocationHandle,
    InvocationOutput,
    InvocationRequest,
    InvocationStatus,
    SubmitResult,
)
from ..sagemaker_async.invocation import RoutingGate
from .clients import THROTTLE_CODES, LambdaClients, error_code, http_status, is_not_found
from .names import ALIAS, PhysicalName

__all__ = ["LambdaInvocation", "decode_token", "request_id_for"]

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_S3_URI = re.compile(r"^s3://(?P<bucket>[^/]+)/(?P<key>.*)$")


def request_id_for(idempotency_key: str) -> str:
    if _SAFE_ID.match(idempotency_key):
        return idempotency_key
    return "k" + hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:40]


def _encode(data: dict[str, str]) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def decode_token(token: str) -> dict[str, str] | None:
    try:
        data = json.loads(token)
    except ValueError:
        return None
    if not isinstance(data, dict) or not {"f", "o", "e"} <= set(data):
        return None
    return {k: str(v) for k, v in data.items()}


def _split(uri: str) -> tuple[str, str]:
    match = _S3_URI.match(uri)
    if not match:
        raise ValueError(f"{uri!r} is not an s3:// URI")
    return match.group("bucket"), match.group("key")


class LambdaInvocation(InvocationAdapter):
    def __init__(self, clients: LambdaClients, *, driver_id: str, routing: RoutingGate) -> None:
        self.clients = clients
        self.driver_id = driver_id
        self._routing = routing

    # -- helpers --------------------------------------------------------------------

    def _handle(self, deployment: DeploymentRecord, request: InvocationRequest, key: str):
        rid = request_id_for(key)
        prefix = request.output_prefix.rstrip("/")
        token = {
            "f": deployment.physical_names[PhysicalName.FUNCTION],
            "o": f"{prefix}/{rid}.json",
            "e": f"{prefix}/{rid}.error.json",
        }
        return InvocationHandle(
            idempotency_key=key,
            driver_id=self.driver_id,
            deployment_id=deployment.deployment_id,
            token=_encode(token),
        )

    def _exists(self, uri: str) -> bool:
        bucket, key = _split(uri)
        try:
            self.clients.s3.head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            if is_not_found(exc) or http_status(exc) == 404:
                return False
            raise
        return True

    def _put(self, uri: str, body: bytes) -> None:
        bucket, key = _split(uri)
        self.clients.s3.put_object(
            Bucket=bucket, Key=key, Body=body, ContentType="application/json"
        )

    @staticmethod
    def _body(request: InvocationRequest, rid: str) -> bytes:
        body: dict[str, Any] = (
            dict(request.payload)
            if request.payload
            else {"inputLocation": request.input_location, "outputPrefix": request.output_prefix}
        )
        body.setdefault("requestId", rid)
        return json.dumps(body, separators=(",", ":")).encode("utf-8")

    # -- adapter ----------------------------------------------------------------------

    def submit(
        self, deployment: DeploymentRecord, request: InvocationRequest, idempotency_key: str
    ) -> SubmitResult:
        if self._routing.is_stopped(deployment):
            return SubmitResult(outcome="not_accepted", handle=None, reason="routes stopped")
        handle = self._handle(deployment, request, idempotency_key)
        token = decode_token(handle.token)
        assert token is not None
        if self._exists(token["o"]) or self._exists(token["e"]):
            return SubmitResult(outcome="accepted", handle=handle)
        call: Callable[..., Any] = self.clients.invoke.invoke
        try:
            resp = call(
                FunctionName=token["f"],
                Qualifier=ALIAS,
                InvocationType="RequestResponse",
                Payload=self._body(request, request_id_for(idempotency_key)),
            )
        except (EndpointConnectionError, ConnectTimeoutError) as exc:
            return SubmitResult(outcome="not_accepted", handle=None, reason=str(exc))
        except (ReadTimeoutError, ConnectionClosedError) as exc:
            return SubmitResult(outcome="ambiguous", handle=handle, reason=str(exc))
        except ClientError as exc:
            status = http_status(exc)
            if error_code(exc) in THROTTLE_CODES or 400 <= status < 500 or is_not_found(exc):
                return SubmitResult(
                    outcome="not_accepted", handle=None, reason=f"{error_code(exc)}: {exc}"
                )
            return SubmitResult(outcome="ambiguous", handle=handle, reason=str(exc))
        payload = resp.get("Payload")
        raw = payload.read() if hasattr(payload, "read") else (payload or b"")
        if resp.get("FunctionError"):
            self._put(token["e"], raw or b"{}")
        else:
            self._put(token["o"], raw or b"null")
        return SubmitResult(outcome="accepted", handle=handle)

    def check(self, handle: InvocationHandle) -> InvocationStatus:
        token = decode_token(handle.token)
        if token is None:
            return InvocationStatus(state="unknown", reason="not a lambda-container handle")
        if self._exists(token["o"]):
            return InvocationStatus(state="succeeded")
        if self._exists(token["e"]):
            return InvocationStatus(state="failed", reason="the function returned an error")
        return InvocationStatus(
            state="failed", reason="no answer was recorded; resubmit with the same key"
        )

    def fetch(self, handle: InvocationHandle) -> InvocationOutput:
        token = decode_token(handle.token)
        if token is None or not self._exists(token["o"]):
            return InvocationOutput(output_location=None)
        return InvocationOutput(output_location=token["o"])
