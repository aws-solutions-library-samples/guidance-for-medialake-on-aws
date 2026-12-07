"""Service Proxy Lambda — generic thin router for AWS service calls.

Deployed in proxy regions to route satellite service requests to locally
available AWS services.  Supports sync and async (task-token) patterns,
plus S3 URI-based data transfer for large payloads (>256 KB).

Request schema::

    {
        "service": "textract",
        "operation": "analyze_document",
        "payload": { ... },          # direct payload (<=256 KB)
        "s3_input": "s3://bucket/key",  # large payload URI
        "s3_output": "s3://bucket/key", # optional output URI
        "taskToken": "...",           # async pattern (19.5)
        "stateMachineArn": "...",     # caller SFN ARN (19.5)
    }

"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TRANSFER_BUCKET = os.environ.get("TRANSFER_BUCKET", "")
ASYNC_MAX_WAIT = int(os.environ.get("ASYNC_PROXY_MAX_WAIT_SECONDS", "900"))
PAYLOAD_THRESHOLD_BYTES = 256 * 1024  # 256 KB

SUPPORTED_SERVICES = frozenset(
    {
        "textract",
        "rekognition",
        "comprehend",
        "transcribe",
        "translate",
        "polly",
        "mediaconvert",
        "bedrock",
    }
)


# ---------------------------------------------------------------------------
# S3 transfer helpers
# ---------------------------------------------------------------------------


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    """Parse ``s3://bucket/key`` into (bucket, key)."""
    if not uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {uri}")
    path = uri[5:]
    bucket, _, key = path.partition("/")
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI: {uri}")
    return bucket, key


@tracer.capture_method
def read_s3_input(s3_uri: str) -> dict[str, Any]:
    """Read JSON payload from S3 Transfer Bucket."""
    bucket, key = _parse_s3_uri(s3_uri)
    s3 = boto3.client("s3")
    response = s3.get_object(Bucket=bucket, Key=key)
    body = response["Body"].read().decode("utf-8")
    return json.loads(body)


@tracer.capture_method
def write_s3_output(s3_uri: str, data: Any) -> None:
    """Write result JSON to S3 Transfer Bucket."""
    bucket, key = _parse_s3_uri(s3_uri)
    s3 = boto3.client("s3")
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(data).encode("utf-8"),
        ContentType="application/json",
    )


def should_use_s3_transfer(payload: Any) -> bool:
    """Return True when payload exceeds the 256 KB threshold."""
    if payload is None:
        return False
    serialized = json.dumps(payload).encode("utf-8")
    return len(serialized) > PAYLOAD_THRESHOLD_BYTES


def upload_payload_to_s3(payload: Any, prefix: str = "proxy-input") -> str:
    """Upload payload to S3 Transfer Bucket and return the S3 URI."""
    import uuid

    key = f"{prefix}/{uuid.uuid4()}.json"
    s3 = boto3.client("s3")
    s3.put_object(
        Bucket=TRANSFER_BUCKET,
        Key=key,
        Body=json.dumps(payload).encode("utf-8"),
        ContentType="application/json",
    )
    return f"s3://{TRANSFER_BUCKET}/{key}"


# ---------------------------------------------------------------------------
# Service routing
# ---------------------------------------------------------------------------


@tracer.capture_method
def route_to_service(service: str, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Route a request to the appropriate AWS service handler."""
    if service not in SUPPORTED_SERVICES:
        raise ValueError(f"Unsupported service: {service}")

    # Each service handler follows the same pattern: create a boto3 client
    # and invoke the requested operation with the payload.
    client = boto3.client(service if service != "bedrock" else "bedrock-runtime")

    # Translate operation name from kebab-case to snake_case for boto3
    boto3_operation = operation.replace("-", "_")

    if not hasattr(client, boto3_operation):
        raise ValueError(f"Unsupported operation '{operation}' for service '{service}'")

    method = getattr(client, boto3_operation)
    result = method(**payload)

    # Remove ResponseMetadata from the result for cleaner output
    result.pop("ResponseMetadata", None)
    return result


# ---------------------------------------------------------------------------
# Async task-token pattern
# ---------------------------------------------------------------------------


@tracer.capture_method
def send_task_success(task_token: str, output: dict[str, Any]) -> None:
    """Call SendTaskSuccess on the caller's Step Functions execution."""
    sfn = boto3.client("stepfunctions")
    sfn.send_task_success(
        taskToken=task_token,
        output=json.dumps(output),
    )
    logger.info("SendTaskSuccess sent", extra={"task_token_prefix": task_token[:20]})


@tracer.capture_method
def send_task_failure(task_token: str, error: str, cause: str) -> None:
    """Call SendTaskFailure on the caller's Step Functions execution."""
    sfn = boto3.client("stepfunctions")
    sfn.send_task_failure(
        taskToken=task_token,
        error=error,
        cause=cause[:256],  # SFN cause limit
    )
    logger.info("SendTaskFailure sent", extra={"error": error})


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Service Proxy Lambda handler.

    Accepts requests with service, operation, payload/s3_input/s3_output,
    and optional taskToken/stateMachineArn for async pattern.
    """
    service = event.get("service", "")
    operation = event.get("operation", "")
    payload = event.get("payload")
    s3_input = event.get("s3_input")
    s3_output = event.get("s3_output")
    task_token = event.get("taskToken")

    # Validate service
    if service not in SUPPORTED_SERVICES:
        error_msg = f"Unsupported service: {service}"
        logger.error(error_msg)
        if task_token:
            send_task_failure(task_token, "UnsupportedService", error_msg)
        return {"status": "error", "error": error_msg}

    if not operation:
        error_msg = "Missing 'operation' field"
        logger.error(error_msg)
        if task_token:
            send_task_failure(task_token, "ValidationError", error_msg)
        return {"status": "error", "error": error_msg}

    # --- First: the (side-effecting) proxied operation ----------------------
    # Separate try-block from the SFN callback: a callback error must
    # never be reported as an operation failure, and must never propagate in a
    # way that makes Lambda retry — and re-execute — a succeeded operation.
    result: dict[str, Any] | None = None
    operation_error: Exception | None = None
    try:
        # Read input from S3 if s3_input provided
        if s3_input:
            logger.info("Reading input from S3", extra={"s3_input": s3_input})
            payload = read_s3_input(s3_input)
        elif payload is None:
            payload = {}

        # Route to service
        result = route_to_service(service, operation, payload)

        # Write output to S3 if s3_output provided
        if s3_output:
            write_s3_output(s3_output, result)
            result = {"s3_output": s3_output}

        metrics.add_metric(name="ServiceProxySuccess", unit=MetricUnit.Count, value=1)
    except Exception as exc:
        operation_error = exc
        logger.exception(
            "Service proxy error",
            extra={"service": service, "operation": operation},
        )
        metrics.add_metric(name="ServiceProxyError", unit=MetricUnit.Count, value=1)

    if not task_token:
        if operation_error is not None:
            return {"status": "error", "error": str(operation_error)}
        return {"status": "ok", "result": result}

    # --- Then: the Step Functions callback ------------------------------------
    if operation_error is None:
        _deliver_callback(
            lambda: send_task_success(task_token, result or {}),
            kind="success",
            task_token=task_token,
        )
        return {"status": "ok", "async": True}

    error_str = str(operation_error)
    _deliver_callback(
        lambda: send_task_failure(task_token, type(operation_error).__name__, error_str),
        kind="failure",
        task_token=task_token,
    )
    return {"status": "error", "async": True, "error": error_str}


# Callback errors that mean the token is already resolved / expired — nothing
# more to deliver, and crucially nothing to retry.
_STALE_TOKEN_CODES = frozenset({"TaskTimedOut", "TaskDoesNotExist", "InvalidToken"})
_CALLBACK_RETRY_DELAYS_SECONDS = (0.5, 1.0, 2.0)


def _deliver_callback(send: Callable[[], None], *, kind: str, task_token: str) -> None:
    """Deliver a SendTask* callback with bounded retry; never fail the operation.

    Transient SFN errors (throttling, 5xx) are retried with backoff. A stale
    token is logged and dropped — the state already moved on. If every attempt
    fails we log at ERROR and emit a metric but do NOT raise: raising would make
    Lambda retry the whole handler and re-run the side-effecting proxied call.
    """
    last_exc: Exception | None = None
    for attempt, delay in enumerate((0.0, *_CALLBACK_RETRY_DELAYS_SECONDS)):
        if delay:
            time.sleep(delay)
        try:
            send()
            return
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in _STALE_TOKEN_CODES:
                logger.warning(
                    "SFN callback skipped: task token no longer valid",
                    extra={"kind": kind, "error_code": code, "task_token_prefix": task_token[:20]},
                )
                metrics.add_metric(
                    name="ServiceProxyCallbackStaleToken", unit=MetricUnit.Count, value=1
                )
                return
            last_exc = exc
            logger.warning(
                "SFN callback failed; retrying",
                extra={"kind": kind, "error_code": code, "attempt": attempt},
            )
        except Exception as exc:  # noqa: BLE001 — network/SDK errors are also retryable
            last_exc = exc
            logger.warning(
                "SFN callback failed; retrying",
                extra={"kind": kind, "error": str(exc), "attempt": attempt},
            )
    logger.error(
        "SFN callback could not be delivered; operation outcome NOT reported to state machine",
        extra={"kind": kind, "error": str(last_exc), "task_token_prefix": task_token[:20]},
    )
    metrics.add_metric(name="ServiceProxyCallbackUndelivered", unit=MetricUnit.Count, value=1)
