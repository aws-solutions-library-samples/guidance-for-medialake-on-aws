"""The ``@async_wait_handler`` decorator for wait-for-async-job nodes.

This decorator implements the async wait lifecycle described below:

1. Parse the SFN event and extract the ``taskToken`` injected by
   Step Functions ``.waitForTaskToken`` integration.
2. Build an :class:`AsyncWaitContext` with pipeline identity, S3
   helpers, and the task token.
3. Read the upstream ``input.json`` to obtain the job_handle.
4. Call the user function with ``(ctx, inputs)`` — the user extracts
   the job handle and returns a :class:`WaitRegistration`.
5. Write a ``pending_jobs`` DynamoDB record with the task token and
   job metadata.
6. Check the S3 completion buffer for an early arrival.
7. If a buffered completion is found, call ``SendTaskSuccess`` or
   ``SendTaskFailure`` immediately so SFN resumes without waiting.
8. On DynamoDB write failure: re-raise so Lambda retries (transient).
9. On buffer check failure: log a warning but do not fail the Lambda
   (the router will handle it when the real event arrives).

The decorator returns ``{"status": "waiting", "job_id": ...}`` to
Lambda — SFN stays paused on the task token until the completion
router or buffer check resumes it.

Behaviour:

* TaskToken extracted from SFN event.
* Job_handle read from upstream node output.
* Pending_jobs DynamoDB record written.
* S3 completion buffer checked after registration.
* Reusable middleware decorator for wait nodes.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from medialake_node_core.errors import NodeContractError

__all__ = [
    "AsyncWaitContext",
    "WaitRegistration",
    "async_wait_handler",
    "register_job_wait",
]

logger = logging.getLogger("node_middleware.async_wait")


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class AsyncWaitContext:
    """Execution context injected into async wait node handlers.

    Carries the SFN task token, pipeline identity fields, S3 helpers,
    resolved configuration, and a structured logger.

    Attributes:
        task_token: The opaque SFN task token for resuming execution.
        s3: An S3 client (boto3) for reading/writing payloads.
        config: Resolved node configuration dict.
        logger: Structured logger with correlation keys injected.
        correlation_id: Cross-pipeline trace id.
        tenant_id: Tenant owning the pipeline.
        pipeline_id: Owning pipeline id.
        execution_id: Current Step Functions execution id.
        instance_id: Unique instance of this node in the pipeline graph.
        data_bucket: Pipeline data bucket name.
        execution_prefix: S3 prefix for the current execution.
    """

    task_token: str
    s3: Any
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = None
    correlation_id: str = ""
    tenant_id: str = ""
    pipeline_id: str = ""
    execution_id: str = ""
    instance_id: str = ""
    data_bucket: str = ""
    execution_prefix: str = ""


@dataclass
class WaitRegistration:
    """Return value from the user function indicating what job to wait for.

    Attributes:
        event_source: The EventBridge source that will emit the
            completion event (e.g. ``"aws.mediaconvert"``).
        job_id: The external job identifier to correlate on.
        metadata: Optional additional metadata to store on the
            pending_jobs record.
    """

    event_source: str
    job_id: str
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_REQUIRED_CONTEXT_FIELDS = (
    "pipeline_id",
    "execution_id",
    "tenant_id",
    "instance_id",
    "data_bucket",
    "execution_prefix",
)


def _get_dynamodb_client(dynamodb_client: Any = None) -> Any:
    """Return the provided DynamoDB client or create one lazily."""
    if dynamodb_client is not None:
        return dynamodb_client
    import boto3

    return boto3.client("dynamodb")


def _get_sfn_client(sfn_client: Any = None) -> Any:
    """Return the provided SFN client or create one lazily."""
    if sfn_client is not None:
        return sfn_client
    import boto3

    return boto3.client("stepfunctions")


def _get_s3_client(s3_client: Any = None) -> Any:
    """Return the provided S3 client or create one lazily."""
    if s3_client is not None:
        return s3_client
    import boto3

    return boto3.client("s3")


def _build_logger(correlation_id: str, context_fields: dict[str, str]) -> Any:
    """Return a structured logger with correlation keys injected."""
    try:
        from aws_lambda_powertools import Logger as PowertoolsLogger

        structured = PowertoolsLogger(service="node_middleware.async_wait")
        structured.append_keys(correlation_id=correlation_id, **context_fields)
        return structured
    except ImportError:
        return logging.getLogger(
            f"node_middleware.async_wait.{context_fields.get('instance_id', 'wait')}"
        )


def _extract_task_token(event: dict[str, Any]) -> str:
    """Extract the SFN task token from the Lambda event.

    Step Functions injects ``taskToken`` at the top level of the event
    when using the ``.waitForTaskToken`` integration pattern.

    Raises:
        NodeContractError: If ``taskToken`` is missing or empty.
    """
    task_token = event.get("taskToken") or ""
    if not task_token:
        msg = "Missing required 'taskToken' in event — is this a .waitForTaskToken invocation?"
        raise NodeContractError(msg)
    return str(task_token)


def _extract_context(event: dict[str, Any]) -> dict[str, Any]:
    """Extract and validate the context block from the event.

    Raises:
        NodeContractError: If required context fields are missing. A malformed
            invocation is a contract violation; a bare ``ValueError`` reached
            Step Functions under a name its Catch does not list.
    """
    ctx_dict = event.get("context")
    if not isinstance(ctx_dict, dict):
        msg = "Missing or invalid 'context' block in event"
        raise NodeContractError(msg)

    missing = [f for f in _REQUIRED_CONTEXT_FIELDS if not ctx_dict.get(f)]
    if missing:
        msg = f"Missing required context fields: {', '.join(missing)}"
        raise NodeContractError(msg)

    return ctx_dict


def _is_missing_object(exc: Exception) -> bool:
    """Whether ``exc`` means the S3 object does not exist (rather than a real failure)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = str((response.get("Error") or {}).get("Code", ""))
        return code in ("NoSuchKey", "404", "NotFound")
    return type(exc).__name__ == "NoSuchKey"


def _read_input_json(s3_client: Any, bucket: str, key: str) -> dict[str, Any]:
    """Read and parse input.json from S3."""
    resp = s3_client.get_object(Bucket=bucket, Key=key)
    body = resp["Body"].read()
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    return json.loads(body)


def _build_pending_job_item(
    *,
    tenant_id: str,
    event_source: str,
    job_id: str,
    task_token: str,
    pipeline_id: str,
    execution_id: str,
    instance_id: str,
    correlation_id: str,
    data_bucket: str,
    execution_prefix: str,
    timeout_seconds: int,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Build the DynamoDB item for the pending_jobs table.

    Key schema:
        PK: TENANT#{tenant_id}
        SK: JOB#{event_source}#{job_id}
        GSI1PK: STATUS#pending
        GSI1SK: timeout_at (epoch number)
    """
    timeout_at = int(time.time()) + timeout_seconds
    output_prefix = f"{execution_prefix}nodes/{instance_id}/"

    item: dict[str, Any] = {
        "PK": {"S": f"TENANT#{tenant_id}"},
        "SK": {"S": f"JOB#{event_source}#{job_id}"},
        "task_token": {"S": task_token},
        "tenant_id": {"S": tenant_id},
        "event_source": {"S": event_source},
        "job_id": {"S": job_id},
        "pipeline_id": {"S": pipeline_id},
        "execution_id": {"S": execution_id},
        "instance_id": {"S": instance_id},
        "correlation_id": {"S": correlation_id},
        "data_bucket": {"S": data_bucket},
        "execution_prefix": {"S": execution_prefix},
        "output_prefix": {"S": output_prefix},
        "timeout_at": {"N": str(timeout_at)},
        "status": {"S": "pending"},
        "GSI1PK": {"S": "STATUS#pending"},
        "GSI1SK": {"N": str(timeout_at)},
        "created_at": {"S": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
    }

    if metadata:
        item["metadata"] = {"S": json.dumps(metadata, default=str)}

    return item


def _register_wait(
    *,
    dynamodb_client: Any,
    table_name: str,
    item: dict[str, Any],
    log: Any,
) -> None:
    """Write the pending_jobs DynamoDB record.

    On failure, re-raises so Lambda retries the invocation.
    """
    try:
        dynamodb_client.put_item(TableName=table_name, Item=item)
    except Exception as exc:
        log.error(
            "Failed to write pending_jobs record",
            extra={"error": str(exc), "pk": item.get("PK"), "sk": item.get("SK")},
        )
        raise


#: Attempts to read the S3 completion buffer before failing the registration.
_BUFFER_CHECK_ATTEMPTS = 3
_BUFFER_CHECK_BACKOFF_SECONDS = 0.2


def _check_buffered_completion(
    *,
    s3_client: Any,
    data_bucket: str,
    tenant_id: str,
    event_source: str,
    job_id: str,
    log: Any,
) -> dict[str, Any] | None:
    """Check the S3 completion buffer for an early arrival.

    Buffer path: ``completion-buffer/{tenant_id}/{event_source}/{job_id}.json``

    Returns:
        The parsed completion event dict if found, else ``None`` (no buffer).

    Raises:
        The last S3 error once :data:`_BUFFER_CHECK_ATTEMPTS` attempts failed
        for any reason other than ``NoSuchKey``. This check is the ONLY
        reader of a buffer the router wrote before the pending row existed: the
        router has already acked its message and exited, so "will rely on
        router" was false. Swallowing a throttle here left a SUCCESS payload
        unread and the execution failed six hours later as AsyncJobTimeout.
        Raising instead fails the invocation so Lambda retries the whole
        registration — ``_register_wait``'s put_item is idempotent on the same
        key, and it already relies on that retry for its own failures.
    """
    buffer_key = f"completion-buffer/{tenant_id}/{event_source}/{job_id}.json"
    last_exc: Exception | None = None
    for attempt in range(1, _BUFFER_CHECK_ATTEMPTS + 1):
        try:
            resp = s3_client.get_object(Bucket=data_bucket, Key=buffer_key)
            body = resp["Body"].read()
            if isinstance(body, bytes):
                body = body.decode("utf-8")
            return json.loads(body)
        except s3_client.exceptions.NoSuchKey:
            return None
        except Exception as exc:
            last_exc = exc
            log.warning(
                "Completion buffer check failed; retrying",
                extra={
                    "error": str(exc),
                    "buffer_key": buffer_key,
                    "attempt": attempt,
                    "attempts": _BUFFER_CHECK_ATTEMPTS,
                },
            )
            if attempt < _BUFFER_CHECK_ATTEMPTS:
                time.sleep(_BUFFER_CHECK_BACKOFF_SECONDS * (2 ** (attempt - 1)))
    log.error(
        "Completion buffer unreadable after retries; failing registration so it is retried",
        extra={"buffer_key": buffer_key, "error": str(last_exc)},
    )
    raise last_exc  # type: ignore[misc]


def _extract_output_paths_from_event(buffered_event: dict[str, Any]) -> dict[str, Any]:
    """Parse producer output paths from a buffered terminal event.

    Handles the MediaConvert ``Job State Change`` shape
    (``detail.outputGroupDetails[].outputDetails[].outputFilePaths[]``) and
    returns ``{output_bucket, proxy_uri, proxy_key}`` for the first ``s3://``
    output. Returns ``{}`` for event shapes without output paths.

    Sources that report no artifact location on the event — Amazon Transcribe
    reports only a job name and a status — legitimately return ``{}`` here. Their
    output location must be pre-computed at submit time and carried on the job
    handle's ``metadata``, which the resume payload merges.
    """
    detail = buffered_event.get("detail", {}) if isinstance(buffered_event, dict) else {}
    for group in detail.get("outputGroupDetails", []) or []:
        for output in group.get("outputDetails", []) or []:
            for path in output.get("outputFilePaths", []) or []:
                if isinstance(path, str) and path.startswith("s3://"):
                    without_scheme = path[len("s3://") :]
                    bucket, _, key = without_scheme.partition("/")
                    return {
                        "output_bucket": bucket,
                        "proxy_uri": path,
                        "proxy_key": key,
                    }
    return {}


# Where each source reports its terminal status inside ``detail``.
#
# MUST stay in step with ``STATUS_PATHS`` in
# ``backend/src/pipelines/workers/async_job_router/correlation.py``. The two
# cannot share a module — this one ships in the node-middleware layer, that one in
# the pipelines service — and the same duplication note already applies to
# ``build_pending_job_item``.
_BUFFERED_STATUS_KEYS: dict[str, str] = {
    "aws.mediaconvert": "status",
    "aws.transcribe": "TranscriptionJobStatus",
    "aws.rekognition": "status",
    "aws.bedrock": "status",
    "media-lake.nodes": "status",
    "media-lake.models": "status",
}

_SUCCESS_STATUS_VALUES = frozenset({"COMPLETE", "COMPLETED", "SUCCEEDED", "SUCCESS"})


def _resolve_buffered_status(event_source: str, buffered_event: dict[str, Any]) -> str | None:
    """Read the terminal status out of a buffered event, source-aware.

    Returns None when the status cannot be located, which the caller treats as a
    FAILURE. That is deliberate: this used to default to ``"COMPLETE"``, so a
    buffered Transcribe failure — whose status lives under
    ``detail.TranscriptionJobStatus``, not ``detail.status`` — resumed the
    execution as a SUCCESS and the pipeline carried on with no transcript while
    reporting success. A false failure is loud and re-runnable; a false success is
    silent and writes nothing.
    """
    detail = buffered_event.get("detail", {}) if isinstance(buffered_event, dict) else {}
    if isinstance(detail, dict):
        key = _BUFFERED_STATUS_KEYS.get(event_source, "status")
        value = detail.get(key)
        if isinstance(value, str) and value:
            return value
        # Tolerate a source whose status sits under the generic key.
        generic = detail.get("status")
        if isinstance(generic, str) and generic:
            return generic
    top_level = buffered_event.get("status") if isinstance(buffered_event, dict) else None
    if isinstance(top_level, str) and top_level:
        return top_level
    return None


def _provider_failure_reason(detail: Any) -> str | None:
    """The provider's own failure reason from a buffered event's ``detail``, if it has one.

    Amazon Transcribe sends ``FailureReason``. AWS Elemental MediaConvert's
    ``status: ERROR`` event sends ``errorCode`` (an integer) and ``errorMessage``; without
    them an unsupported codec, a corrupt file and a too-small frame all read the same.
    The async job router reads the same shapes for the non-buffered path.
    """
    if not isinstance(detail, dict):
        return None
    error_message = str(detail.get("errorMessage") or "").strip()
    if error_message:
        error_code = str(detail.get("errorCode") or "").strip()
        return f"{error_code}: {error_message}" if error_code else error_message
    failure_reason = detail.get("FailureReason")
    if isinstance(failure_reason, str) and failure_reason.strip():
        return failure_reason.strip()
    return None


def _process_buffered_completion(
    *,
    sfn_client: Any,
    s3_client: Any,
    task_token: str,
    data_bucket: str,
    output_prefix: str,
    tenant_id: str,
    event_source: str,
    job_id: str,
    buffered_event: dict[str, Any],
    log: Any,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Process a buffered completion event immediately.

    Writes output.json and calls SendTaskSuccess (or SendTaskFailure
    for error events), then deletes the buffer file.

    The output mirrors the async-job router's success output so a
    downstream node (e.g. mediaconvert-proxy-finalize) sees the same
    contract on the early-arrival (buffer) path as on the normal
    router-resume path: the upstream job_handle ``metadata`` (carrying
    e.g. ``source_asset_id``) and the producer ``output_paths`` parsed
    from the terminal event (the artifact location).
    """
    # The buffer stores the full EventBridge event; where the status lives inside
    # it is source-specific (see _resolve_buffered_status).
    status = _resolve_buffered_status(event_source, buffered_event)
    if status is None:
        log.error(
            "Buffered completion carries no readable status — failing the task",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "reason": "status_not_found",
            },
        )
    is_success = status is not None and status.upper() in _SUCCESS_STATUS_VALUES

    if is_success:
        # Write output.json
        output_data = {
            "job_handle": {
                "event_source": event_source,
                "job_id": job_id,
                "metadata": metadata or {},
            },
            "terminal_status": status,
            "output_paths": _extract_output_paths_from_event(buffered_event),
            "completed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": "buffered_completion",
        }
        output_key = f"{output_prefix}output.json"
        # Wrap in the node-IO envelope so the downstream node reads our payload
        # via ``inputs.data`` (the reader builds NodeInput from
        # ``{data, source_instance_id, source_handle, artifacts}``). A flat dict
        # is silently read as an empty input.
        instance_id = output_prefix.rstrip("/").rsplit("/", 1)[-1]
        envelope = {
            "data": output_data,
            "source_instance_id": instance_id,
            "source_handle": "",
            "artifacts": {},
        }
        s3_client.put_object(
            Bucket=data_bucket,
            Key=output_key,
            Body=json.dumps(envelope, default=str).encode("utf-8"),
            ContentType="application/json",
        )
        output_uri = f"s3://{data_bucket}/{output_key}"

        # Resume SFN with success
        sfn_client.send_task_success(
            taskToken=task_token,
            output=json.dumps({"payload_uri": output_uri, "status": "completed"}),
        )
        log.info(
            "Processed buffered completion — SFN resumed via SendTaskSuccess",
            extra={"event_source": event_source, "job_id": job_id},
        )
    else:
        # Write error.json
        detail = buffered_event.get("detail", {}) if isinstance(buffered_event, dict) else {}
        provider_reason = _provider_failure_reason(detail)
        error_data = {
            "job_handle": {
                "event_source": event_source,
                "job_id": job_id,
            },
            "terminal_status": status or "UNKNOWN",
            "error": buffered_event.get("error", "ExternalJobFailed"),
            "cause": buffered_event.get(
                "cause",
                provider_reason or f"Job {job_id} failed with status {status or 'UNKNOWN'}",
            ),
            "completed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": "buffered_completion",
        }
        error_key = f"{output_prefix}error.json"
        s3_client.put_object(
            Bucket=data_bucket,
            Key=error_key,
            Body=json.dumps(error_data, default=str).encode("utf-8"),
            ContentType="application/json",
        )

        # Resume SFN with failure. Reuse the cause written to error.json so the
        # provider's own reason (e.g. Transcribe's FailureReason) reaches the
        # execution history, where an operator actually looks, instead of a
        # generic "failed with status FAILED".
        sfn_client.send_task_failure(
            taskToken=task_token,
            error="ExternalJobFailed",
            cause=str(error_data["cause"])[:256],
        )
        log.info(
            "Processed buffered completion — SFN resumed via SendTaskFailure",
            extra={"event_source": event_source, "job_id": job_id, "status": status},
        )

    # Delete the buffer file
    buffer_key = f"completion-buffer/{tenant_id}/{event_source}/{job_id}.json"
    try:
        s3_client.delete_object(Bucket=data_bucket, Key=buffer_key)
    except Exception as exc:
        log.warning(
            "Failed to delete completion buffer file",
            extra={"error": str(exc), "buffer_key": buffer_key},
        )


# ---------------------------------------------------------------------------
# The decorator
# ---------------------------------------------------------------------------


def async_wait_handler(
    func: Callable[..., WaitRegistration],
) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """Wrap an async wait node handler with the registration lifecycle.

    The decorated callable accepts the Lambda ``(event, context)`` pair
    and implements the full wait-for-async-job lifecycle:

    1. Extract ``taskToken`` from the SFN event.
    2. Parse the ``context`` block and build an :class:`AsyncWaitContext`.
    3. Read ``input.json`` from S3 to get the upstream job_handle.
    4. Call the user function with ``(ctx, inputs)`` — user returns
       a :class:`WaitRegistration`.
    5. Write the ``pending_jobs`` DynamoDB record.
    6. Check the S3 completion buffer for early arrivals.
    7. If buffered: call SendTaskSuccess/Failure immediately.
    8. Return ``{"status": "waiting", "job_id": ...}`` to Lambda.

    Args:
        func: A user handler with signature
            ``(ctx: AsyncWaitContext, inputs: dict) -> WaitRegistration``.

    Returns:
        The wrapped Lambda handler.
    """

    @functools.wraps(func)
    def wrapper(event: dict[str, Any], lambda_context: Any = None) -> dict[str, Any]:
        # ---- Extract taskToken
        task_token = _extract_task_token(event)

        # ---- Parse context and build AsyncWaitContext
        ctx_dict = _extract_context(event)

        tenant_id = str(ctx_dict["tenant_id"])
        pipeline_id = str(ctx_dict["pipeline_id"])
        execution_id = str(ctx_dict["execution_id"])
        instance_id = str(ctx_dict["instance_id"])
        data_bucket = str(ctx_dict["data_bucket"])
        execution_prefix = str(ctx_dict["execution_prefix"])
        correlation_id = str(ctx_dict.get("correlation_id") or "")
        config = ctx_dict.get("config") or {}

        log = _build_logger(
            correlation_id=correlation_id,
            context_fields={
                "tenant_id": tenant_id,
                "pipeline_id": pipeline_id,
                "execution_id": execution_id,
                "instance_id": instance_id,
            },
        )

        s3_client = _get_s3_client()

        wait_ctx = AsyncWaitContext(
            task_token=task_token,
            s3=s3_client,
            config=config if isinstance(config, dict) else {},
            logger=log,
            correlation_id=correlation_id,
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
        )

        # ---- read this node's own input.json
        # Wave-1 nodes read the trigger-seeded input.json; downstream wait nodes
        # (the common case) have none here and get their input from the input-assembly stage.
        bucket = data_bucket
        key = f"{execution_prefix}nodes/{instance_id}/input.json"

        try:
            raw_input = _read_input_json(s3_client, bucket, key)
        except Exception as exc:
            # A missing input.json is the normal case for a downstream wait node, so
            # it is not worth a warning on every run. Anything else (access, KMS,
            # a corrupt body) still is.
            if _is_missing_object(exc):
                log.debug("No input.json for this node, using empty input")
            else:
                log.warning(
                    "Failed to read input.json, using empty input", extra={"error": str(exc)}
                )
            raw_input = {}

        inputs = raw_input.get("data", {}) if isinstance(raw_input, dict) else {}

        # ---- wave-based input assembly (S3)
        # Under wave execution a node's input is assembled from the upstream
        # ``output.json`` referenced by ``context.input_sources`` (primary
        # source, index 0) rather than SFN-state threading. This wait node is
        # never wave-1, so its own ``input.json`` above is not seeded — the
        # primary source's output (e.g. the mediaconvert-submit job_handle) is
        # the real input. The own-input.json path remains the wave-1 fallback
        # (no input_sources), mirroring the ``@node_handler`` decorator.
        input_sources = ctx_dict.get("input_sources")
        if isinstance(input_sources, list) and input_sources:
            primary = input_sources[0]
            if isinstance(primary, dict) and primary.get("instance_id"):
                src_instance = str(primary["instance_id"])
                src_key = f"{execution_prefix}nodes/{src_instance}/output.json"
                try:
                    src_env = _read_input_json(s3_client, data_bucket, src_key)
                except Exception as exc:
                    log.warning(
                        "Failed to read upstream output.json for primary input source",
                        extra={"source_instance_id": src_instance, "error": str(exc)},
                    )
                    src_env = None
                if isinstance(src_env, dict):
                    inputs = src_env.get("data", {}) or {}

        # ---- Call user function
        registration = func(wait_ctx, inputs)

        if not isinstance(registration, WaitRegistration):
            msg = f"User function must return a WaitRegistration, got {type(registration).__name__}"
            raise TypeError(msg)

        if not registration.event_source or not registration.job_id:
            msg = "WaitRegistration must have non-empty event_source and job_id"
            raise ValueError(msg)

        # ---- Write pending_jobs DynamoDB record
        table_name = os.environ.get("PENDING_JOBS_TABLE", "pending-jobs")
        # 21600s (6h) default — must stay in lockstep with the SFN state's
        # TimeoutSeconds default (sfn_generator._build_task_token_state):
        # the sweeper fails jobs past timeout_at, the SFN state past
        # TimeoutSeconds; mismatched defaults would make one race the other.
        timeout_seconds = int(config.get("timeout_seconds", 21600))
        dynamodb_client = _get_dynamodb_client()

        item = _build_pending_job_item(
            tenant_id=tenant_id,
            event_source=registration.event_source,
            job_id=registration.job_id,
            task_token=task_token,
            pipeline_id=pipeline_id,
            execution_id=execution_id,
            instance_id=instance_id,
            correlation_id=correlation_id,
            data_bucket=data_bucket,
            execution_prefix=execution_prefix,
            timeout_seconds=timeout_seconds,
            metadata=registration.metadata,
        )

        _register_wait(
            dynamodb_client=dynamodb_client,
            table_name=table_name,
            item=item,
            log=log,
        )

        log.info(
            "Registered pending job",
            extra={
                "event_source": registration.event_source,
                "job_id": registration.job_id,
                "timeout_seconds": timeout_seconds,
            },
        )

        # ---- Check S3 completion buffer
        buffered = _check_buffered_completion(
            s3_client=s3_client,
            data_bucket=data_bucket,
            tenant_id=tenant_id,
            event_source=registration.event_source,
            job_id=registration.job_id,
            log=log,
        )

        if buffered:
            output_prefix = f"{execution_prefix}nodes/{instance_id}/"
            sfn_client = _get_sfn_client()
            _process_buffered_completion(
                sfn_client=sfn_client,
                s3_client=s3_client,
                task_token=task_token,
                data_bucket=data_bucket,
                output_prefix=output_prefix,
                tenant_id=tenant_id,
                event_source=registration.event_source,
                job_id=registration.job_id,
                buffered_event=buffered,
                log=log,
                metadata=registration.metadata,
            )

        # ---- Return to Lambda (SFN stays paused)
        return {
            "status": "waiting",
            "job_id": registration.job_id,
            "event_source": registration.event_source,
        }

    return wrapper


def register_job_wait(
    ctx: Any,
    *,
    event_source: str,
    job_id: str,
    metadata: dict[str, Any] | None = None,
    timeout_seconds: int | None = None,
    dynamodb_client: Any = None,
    s3_client: Any = None,
    sfn_client: Any = None,
) -> dict[str, Any]:
    """Park a ``node_handler`` task-token node on one external job.

    The ``async_wait_handler`` decorator above is the whole wait node; this is the
    SAME registration (the ``pending_jobs`` record, then the completion
    buffer) for a node that is ALSO a regular ``node_handler`` — one that submits
    the job itself and then suspends on the iteration's token. That is the shape
    a per-item async job needs under ``map-items``: the compiler gives a
    ``task_token`` processor one ``.waitForTaskToken`` Task per chunk, the node
    writes its chunk output, calls this, and returns; the completion router's
    ``SendTaskSuccess`` resumes exactly that iteration when the job's event
    lands. No Lambda holds the clock while the job queues, which is the point:
    a job that sits in a backlog for an hour costs nothing but the wait.

    ``ctx`` is a :class:`~medialake_node_core.context.NodeContext` carrying the
    injected ``task_token``; a missing token is a compiler/wiring fault (the node
    was given the fire-and-forget shape) and is refused loudly rather than
    registering a wait nothing can ever resume.

    Returns the ``{status, job_id, event_source}`` ack the wait node returns.
    """
    task_token = str(getattr(ctx, "task_token", "") or "")
    if not task_token:
        raise RuntimeError(
            "register_job_wait called without a Step Functions task token. The node must be "
            "declared execution_pattern 'task_token' so the compiler injects $$.Task.Token; "
            "without one the pending_jobs record could never be resumed."
        )
    if not event_source or not job_id:
        raise ValueError("register_job_wait requires a non-empty event_source and job_id")
    log = getattr(ctx, "logger", None) or logger
    tenant_id = str(getattr(ctx, "tenant_id", "") or "")
    data_bucket = str(getattr(ctx, "data_bucket", "") or "")
    execution_prefix = str(getattr(ctx, "execution_prefix", "") or "")
    instance_id = str(getattr(ctx, "instance_id", "") or "")
    config = getattr(ctx, "config", None) or {}
    if timeout_seconds is None:
        timeout_seconds = int(config.get("timeout_seconds", 21600))
    metadata = dict(metadata or {})

    table_name = os.environ.get("PENDING_JOBS_TABLE", "pending-jobs")
    item = _build_pending_job_item(
        tenant_id=tenant_id,
        event_source=event_source,
        job_id=job_id,
        task_token=task_token,
        pipeline_id=str(getattr(ctx, "pipeline_id", "") or ""),
        execution_id=str(getattr(ctx, "execution_id", "") or ""),
        instance_id=instance_id,
        correlation_id=str(getattr(ctx, "correlation_id", "") or ""),
        data_bucket=data_bucket,
        execution_prefix=execution_prefix,
        timeout_seconds=int(timeout_seconds),
        metadata=metadata,
    )
    _register_wait(
        dynamodb_client=dynamodb_client or _get_dynamodb_client(),
        table_name=table_name,
        item=item,
        log=log,
    )
    log.info(
        "Registered pending job",
        extra={
            "event_source": event_source,
            "job_id": job_id,
            "timeout_seconds": timeout_seconds,
        },
    )
    s3 = s3_client or _get_s3_client()
    buffered = _check_buffered_completion(
        s3_client=s3,
        data_bucket=data_bucket,
        tenant_id=tenant_id,
        event_source=event_source,
        job_id=job_id,
        log=log,
    )
    if buffered:
        _process_buffered_completion(
            sfn_client=sfn_client or _get_sfn_client(),
            s3_client=s3,
            task_token=task_token,
            data_bucket=data_bucket,
            output_prefix=f"{execution_prefix}nodes/{instance_id}/",
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            buffered_event=buffered,
            log=log,
            metadata=metadata,
        )
    return {"status": "waiting", "job_id": job_id, "event_source": event_source}
