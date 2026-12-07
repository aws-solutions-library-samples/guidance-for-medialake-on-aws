"""Ask a connector's worker to do something: ``{"action": ...}`` in, an envelope out.

The platform invokes a connector's worker Lambda with ``{"action": <name>, ...}``:

* synchronously (``RequestResponse``) when a route answers with the worker's result —
  ``list_available_sources``, ``read_range``;
* asynchronously (``Event``) when nothing waits for it — ``observe`` after a source is
  watched.

The worker answers ``{"ok": true, "result": {...}}`` or
``{"ok": false, "error": {"status": <http>, "code": "<CODE>", "message": "..."}}``. A
refusal reaches the caller as :class:`WorkerCallFailed` carrying the worker's own status
and code, so a route passes them through. Everything else — the function raised
(``FunctionError``), its answer is not an envelope, it could not be reached — is the
platform's failure and maps to a 5xx of its own (:data:`WORKER_FAILED` and friends).

Where the worker runs: a ``poll`` connector's worker is provisioned in this deployment's
own account and region only. A worker recorded anywhere else is refused
(:data:`WORKER_UNREACHABLE`) rather than invoked with credentials that cannot reach it.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: The worker raised, or its answer is not an envelope.
WORKER_FAILED = "WORKER_FAILED"
WORKER_RESPONSE_INVALID = "WORKER_RESPONSE_INVALID"
#: Lambda refused the invocation (throttled, or unavailable).
WORKER_THROTTLED = "WORKER_THROTTLED"
WORKER_UNAVAILABLE = "WORKER_UNAVAILABLE"
#: The worker did not answer within the time a synchronous route has.
WORKER_TIMEOUT = "WORKER_TIMEOUT"
#: The connector has no worker, or one this deployment cannot invoke.
CONNECTOR_NOT_PROVISIONED = "CONNECTOR_NOT_PROVISIONED"
WORKER_UNREACHABLE = "WORKER_UNREACHABLE"

#: Below API Gateway's 29 s integration limit, so a slow worker is a 504 the caller can
#: read rather than a gateway timeout with no body.
SYNC_READ_TIMEOUT_SECONDS = 27


class WorkerCallFailed(Exception):
    """A worker call that did not produce a result: the HTTP shape to answer with."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


_client: Any = None


def _default_client() -> Any:
    """A Lambda client for this region whose read timeout fits a synchronous route."""
    global _client
    if _client is None:
        import boto3
        from botocore.config import Config

        _client = boto3.client(
            "lambda",
            region_name=os.environ.get("AWS_REGION", "us-east-1"),
            config=Config(
                connect_timeout=3,
                read_timeout=SYNC_READ_TIMEOUT_SECONDS,
                # A retried read_range would only double the wait; the caller retries.
                retries={"max_attempts": 1, "mode": "standard"},
            ),
        )
    return _client


def worker_function(item: Mapping[str, Any]) -> str:
    """The function to invoke for a connector, or :class:`WorkerCallFailed`.

    Refuses a worker recorded in another account or region: only this deployment's own
    workers are dispatched to.
    """
    name = str(item.get("lambda_function_name") or "")
    arn = str(item.get("lambda_function_arn") or "")
    if not (name or arn):
        raise WorkerCallFailed(
            409, CONNECTOR_NOT_PROVISIONED, "The connector has no worker to ask yet"
        )
    region = os.environ.get("AWS_REGION", "us-east-1")
    account = os.environ.get("AWS_ACCOUNT_ID", "")
    parts = arn.split(":")
    arn_region = parts[3] if len(parts) > 6 else ""
    arn_account = parts[4] if len(parts) > 6 else ""
    elsewhere = (arn_region and arn_region != region) or (
        account and arn_account and arn_account != account
    )
    for key, here in (("deployment_region", region), ("deployment_account_id", account)):
        recorded = str(item.get(key) or "")
        if recorded and here and recorded != here:
            elsewhere = True
    if elsewhere:
        raise WorkerCallFailed(
            409,
            WORKER_UNREACHABLE,
            "The connector's worker runs outside this deployment's account and region; "
            "its actions can be dispatched only to workers in the primary deployment",
        )
    return arn or name


def _client_error(exc: Exception) -> WorkerCallFailed:
    code = ""
    response = getattr(exc, "response", None)
    if isinstance(response, Mapping):
        code = str((response.get("Error") or {}).get("Code") or "")
    if code in ("TooManyRequestsException", "ThrottlingException"):
        return WorkerCallFailed(429, WORKER_THROTTLED, "The connector's worker is busy; retry")
    if code == "ResourceNotFoundException":
        return WorkerCallFailed(409, CONNECTOR_NOT_PROVISIONED, "The connector's worker is gone")
    return WorkerCallFailed(502, WORKER_UNAVAILABLE, "The connector's worker could not be invoked")


def _is_timeout(exc: Exception) -> bool:
    from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError

    return isinstance(exc, (ReadTimeoutError, ConnectTimeoutError))


def parse_envelope(raw: bytes | str | None) -> Any:
    """The ``result`` of a worker's answer, or :class:`WorkerCallFailed`."""
    try:
        envelope = json.loads(raw or b"")
    except (TypeError, ValueError):
        raise WorkerCallFailed(
            502,
            WORKER_RESPONSE_INVALID,
            "The connector's worker answered with something unreadable",
        ) from None
    if not isinstance(envelope, Mapping) or not isinstance(envelope.get("ok"), bool):
        raise WorkerCallFailed(
            502, WORKER_RESPONSE_INVALID, "The connector's worker answered without an envelope"
        )
    if envelope["ok"]:
        return envelope.get("result")
    error = envelope.get("error")
    error = error if isinstance(error, Mapping) else {}
    status = error.get("status")
    code = error.get("code")
    if (
        isinstance(status, bool)
        or not isinstance(status, int)
        or not 400 <= status <= 599
        or not isinstance(code, str)
        or not code
    ):
        raise WorkerCallFailed(
            502, WORKER_RESPONSE_INVALID, "The connector's worker refused without a status and code"
        )
    message = error.get("message")
    return_message = message if isinstance(message, str) and message else code
    raise WorkerCallFailed(status, code, return_message)


def invoke_worker(
    item: Mapping[str, Any],
    action: str,
    payload: Mapping[str, Any] | None = None,
    *,
    asynchronous: bool = False,
    lambda_client: Any = None,
) -> Any:
    """Invoke the connector's worker with ``{"action": action, **payload}``.

    Synchronously: the worker's ``result``, or :class:`WorkerCallFailed` with the
    worker's status and code (or the platform's own 4xx/5xx when the call itself
    failed). Asynchronously: ``None`` once Lambda accepted the event.
    """
    function = worker_function(item)
    event = {**dict(payload or {}), "action": action}
    client = lambda_client or _default_client()
    try:
        response = client.invoke(
            FunctionName=function,
            InvocationType="Event" if asynchronous else "RequestResponse",
            Payload=json.dumps(event, separators=(",", ":")).encode("utf-8"),
        )
    except Exception as exc:  # noqa: BLE001 — classified below
        if _is_timeout(exc):
            raise WorkerCallFailed(
                504, WORKER_TIMEOUT, "The connector's worker did not answer in time"
            ) from exc
        logger.warning(
            "Worker invoke failed",
            extra={
                "connector_id": item.get("connector_id"),
                "action": action,
                "error": type(exc).__name__,
            },
        )
        raise _client_error(exc) from exc
    if asynchronous:
        if int(response.get("StatusCode") or 0) != 202:
            raise WorkerCallFailed(
                502, WORKER_UNAVAILABLE, "Lambda did not accept the event for the worker"
            )
        return None
    body = response.get("Payload")
    raw = body.read() if hasattr(body, "read") else body
    if response.get("FunctionError"):
        # Never echo the worker's stack trace (it may carry URLs); the log has the type.
        logger.error(
            "Worker raised",
            extra={
                "connector_id": item.get("connector_id"),
                "action": action,
                "function_error": response.get("FunctionError"),
            },
        )
        raise WorkerCallFailed(502, WORKER_FAILED, "The connector's worker failed")
    return parse_envelope(raw)
