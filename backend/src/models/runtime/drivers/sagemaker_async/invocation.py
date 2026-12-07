"""The ``sagemaker-async`` invocation adapter over ``InvokeEndpointAsync``.

Every call is keyed by the caller's idempotency key, sent as the ``InferenceId`` (a key
outside ``[A-Za-z0-9._-]{1,64}`` is replaced by a SHA-256 prefix, which is still a
function of the key). The response file name is ``<InferenceId>.out`` (``Filename``),
so the output location is a pure function of the endpoint config and the key:

* ``submit`` → ``accepted`` with a durable handle naming the ``OutputLocation`` and
  ``FailureLocation``; ``not_accepted`` (no handle) when SageMaker refused before
  queueing — a 4xx such as ``ValidationError`` (unknown endpoint, bad input) or
  ``ModelNotReadyException``, a connection that was never made, or a Deployment whose
  routes are stopped; ``ambiguous`` (handle computed from the key) when the request may
  have been sent — a read timeout, a dropped connection or a 5xx.
* A replayed ``submit`` whose output or failure object already exists returns the same
  handle without sending again. SageMaker has no server-side de-duplication of an
  ``InferenceId``: a replay of a request still in the queue re-sends it, and the second
  run writes the same output key.
* ``check`` is ``HeadObject`` on the output key (``succeeded``) and the failure key
  (``failed``); neither yet is ``pending``. ``fetch`` is ``GetObject`` on the output.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any, Protocol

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
from .clients import SageMakerClients, error_code, http_status, is_not_found
from .names import IoPaths, PhysicalName

__all__ = [
    "RoutingGate",
    "SageMakerInvocation",
    "TableRoutingGate",
    "decode_token",
    "inference_id_for",
]

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_S3_URI = re.compile(r"^s3://(?P<bucket>[^/]+)/(?P<key>.*)$")


class RoutingGate(Protocol):
    """Whether new work may be routed to a Deployment (``drain``: stop new routes).

    Routing is the runtime table's job: the worker sets the Deployment ``draining``
    before it calls ``drain``, and consumers route only to ``ready`` Deployments. The
    driver asks the gate so ``observe`` can report ``draining`` and ``submit`` can refuse
    new work for a Deployment the table has stopped routing to.
    """

    def stop(self, deployment: DeploymentRecord) -> None: ...

    def is_stopped(self, deployment: DeploymentRecord) -> bool: ...


class TableRoutingGate:
    """The production gate: the table's ``draining`` status already stopped the routes.

    ``stop`` makes no call (the worker's status transition precedes ``drain``), and the
    driver never re-derives the table's answer, so ``is_stopped`` is False here — the
    consumer's routing, not the driver, is what refuses a draining Deployment.
    """

    def stop(self, deployment: DeploymentRecord) -> None:
        del deployment

    def is_stopped(self, deployment: DeploymentRecord) -> bool:
        del deployment
        return False


def inference_id_for(idempotency_key: str) -> str:
    if _SAFE_ID.match(idempotency_key):
        return idempotency_key
    return "k" + hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:40]


def _encode_token(data: dict[str, str]) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def decode_token(token: str) -> dict[str, str] | None:
    try:
        data = json.loads(token)
    except ValueError:
        return None
    if not isinstance(data, dict) or not {"e", "i", "o", "f", "p"} <= set(data):
        return None
    return {k: str(v) for k, v in data.items()}


def _split(uri: str) -> tuple[str, str]:
    match = _S3_URI.match(uri)
    if not match:
        raise ValueError(f"{uri!r} is not an s3:// URI")
    return match.group("bucket"), match.group("key")


class SageMakerInvocation(InvocationAdapter):
    def __init__(
        self,
        clients: SageMakerClients,
        *,
        driver_id: str,
        io_for: Callable[[DeploymentRecord], IoPaths],
        routing: RoutingGate,
    ) -> None:
        self._clients = clients
        self._driver_id = driver_id
        self._io_for = io_for
        self._routing = routing

    # -- submit ------------------------------------------------------------------

    def _handle(
        self,
        deployment: DeploymentRecord,
        request: InvocationRequest,
        idempotency_key: str,
        *,
        output: str | None = None,
        failure: str | None = None,
    ) -> tuple[InvocationHandle, str, str | None]:
        io = self._io_for(deployment)
        inference_id = inference_id_for(idempotency_key)
        extension = self._extension(io, request.output_prefix)
        base_out = io.s3_output_path + (f"{extension}/" if extension else "")
        base_fail = io.s3_failure_path + (f"{extension}/" if extension else "")
        filename = f"{inference_id}.out"
        token = {
            "e": deployment.physical_names[PhysicalName.ENDPOINT],
            "i": inference_id,
            "o": output or base_out + filename,
            "f": failure or base_fail + filename,
            "p": request.output_prefix.rstrip("/"),
        }
        handle = InvocationHandle(
            idempotency_key=idempotency_key,
            driver_id=self._driver_id,
            deployment_id=deployment.deployment_id,
            token=_encode_token(token),
        )
        return handle, filename, extension

    @staticmethod
    def _extension(io: IoPaths, output_prefix: str) -> str | None:
        """A requested prefix under the endpoint's output path becomes ``S3OutputPathExtension``."""
        wanted = output_prefix.rstrip("/") + "/"
        if wanted.startswith(io.s3_output_path) and wanted != io.s3_output_path:
            return wanted[len(io.s3_output_path) :].strip("/")
        return None

    def submit(
        self, deployment: DeploymentRecord, request: InvocationRequest, idempotency_key: str
    ) -> SubmitResult:
        if self._routing.is_stopped(deployment):
            return SubmitResult(outcome="not_accepted", handle=None, reason="deployment draining")
        handle, filename, extension = self._handle(deployment, request, idempotency_key)
        if self.check(handle).state in ("succeeded", "failed"):
            return SubmitResult(outcome="accepted", handle=handle, reason="already completed")
        token = decode_token(handle.token)
        assert token is not None
        kwargs: dict[str, Any] = {
            "EndpointName": token["e"],
            "InferenceId": token["i"],
            "ContentType": request.content_type,
            "Filename": filename,
            "InvocationTimeoutSeconds": int(deployment.config["invocation_timeout_seconds"]),
        }
        if extension:
            kwargs["S3OutputPathExtension"] = extension
        if request.input_location:
            kwargs["InputLocation"] = request.input_location
        else:
            kwargs["Body"] = json.dumps(request.payload, sort_keys=True).encode("utf-8")
        try:
            resp = self._clients.runtime.invoke_endpoint_async(**kwargs)
        except (EndpointConnectionError, ConnectTimeoutError) as exc:
            # Never connected: nothing was sent.
            return SubmitResult(outcome="not_accepted", handle=None, reason=str(exc))
        except (ReadTimeoutError, ConnectionClosedError) as exc:
            return SubmitResult(outcome="ambiguous", handle=handle, reason=str(exc))
        except ClientError as exc:
            status = http_status(exc)
            reason = f"{error_code(exc)}: {exc.response.get('Error', {}).get('Message', '')}"
            if 400 <= status < 500:
                return SubmitResult(outcome="not_accepted", handle=None, reason=reason)
            return SubmitResult(outcome="ambiguous", handle=handle, reason=reason)
        if resp.get("OutputLocation") or resp.get("FailureLocation"):
            handle, _, _ = self._handle(
                deployment,
                request,
                idempotency_key,
                output=resp.get("OutputLocation"),
                failure=resp.get("FailureLocation"),
            )
        return SubmitResult(outcome="accepted", handle=handle)

    # -- check / fetch -------------------------------------------------------------

    def _exists(self, uri: str) -> bool:
        bucket, key = _split(uri)
        try:
            self._clients.s3.head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            if is_not_found(exc) or http_status(exc) == 404:
                return False
            raise
        return True

    def check(self, handle: InvocationHandle) -> InvocationStatus:
        token = decode_token(handle.token)
        if token is None or handle.driver_id != self._driver_id:
            return InvocationStatus(state="unknown", reason="not a sagemaker-async handle")
        try:
            if self._exists(token["o"]):
                return InvocationStatus(state="succeeded")
            if self._exists(token["f"]):
                return InvocationStatus(state="failed", reason=f"failure payload at {token['f']}")
        except ClientError as exc:
            return InvocationStatus(state="unknown", reason=f"{error_code(exc)}: {exc}")
        return InvocationStatus(state="pending", reason="no output or failure object yet")

    def fetch(self, handle: InvocationHandle) -> InvocationOutput:
        token = decode_token(handle.token)
        if token is None:
            return InvocationOutput(output_location=None)
        bucket, key = _split(token["o"])
        try:
            obj = self._clients.s3.get_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            if is_not_found(exc) or http_status(exc) == 404:
                return InvocationOutput(output_location=None)
            raise
        if token["o"].startswith(token["p"] + "/"):
            return InvocationOutput(output_location=token["o"])
        # The endpoint config fixes where SageMaker writes; a caller that asked for another
        # prefix gets the payload inline, with the location it was written to.
        raw = obj["Body"].read()
        try:
            body: Any = json.loads(raw)
        except ValueError:
            body = raw.decode("utf-8", errors="replace")
        return InvocationOutput(
            output_location=None, inline={"outputLocation": token["o"], "body": body}
        )
