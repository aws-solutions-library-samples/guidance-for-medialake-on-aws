"""S3 persistence helpers for the AsyncJobCompletionRouter.

Handles writing terminal_event.json, output.json, error.json, and
completion-buffer files to S3 for checkpointing and downstream consumption.

"""

from __future__ import annotations

import json
from typing import Any


def write_terminal_event(
    s3_client: Any,
    data_bucket: str,
    output_prefix: str,
    event_detail: dict,
) -> str:
    """Write terminal_event.json to S3 BEFORE calling SendTaskSuccess/Failure.

    This checkpoint captures the full raw EventBridge event detail so that
    downstream finalize nodes can inspect what completion event was received.

    Args:
        s3_client: Boto3 S3 client.
        data_bucket: The pipeline data bucket name.
        output_prefix: The wait node's S3 execution prefix
            (e.g., executions/{tenant}/{pipeline}/{exec}/nodes/{instance}/).
        event_detail: The full raw EventBridge event dict.

    Returns:
        The S3 URI of the written terminal_event.json file.
    """
    key = f"{output_prefix}terminal_event.json"
    body = json.dumps(event_detail, default=str)

    s3_client.put_object(
        Bucket=data_bucket,
        Key=key,
        Body=body.encode("utf-8"),
        ContentType="application/json",
    )

    return f"s3://{data_bucket}/{key}"


def write_output_json(
    s3_client: Any,
    data_bucket: str,
    output_prefix: str,
    output_data: dict,
) -> str:
    """Write output.json to the wait node's S3 execution prefix.

    This is the payload that the finalize node will read as its input.

    Args:
        s3_client: Boto3 S3 client.
        data_bucket: The pipeline data bucket name.
        output_prefix: The wait node's S3 execution prefix.
        output_data: The output dict containing job_handle, terminal_status,
            terminal_event_ref, submitted_request_ref, output_paths, completed_at.

    Returns:
        The S3 URI of the written output.json file.
    """
    key = f"{output_prefix}output.json"
    # Wrap in the node-IO envelope so the downstream node reads our payload via
    # ``inputs.data``. The node-middleware reader builds NodeInput from
    # ``{data, source_instance_id, source_handle, artifacts}``; a flat dict here
    # is silently read as an empty input (output_paths / job_handle dropped).
    instance_id = output_prefix.rstrip("/").rsplit("/", 1)[-1]
    envelope = {
        "data": output_data,
        "source_instance_id": instance_id,
        "source_handle": "",
        "artifacts": {},
    }
    body = json.dumps(envelope, default=str)

    s3_client.put_object(
        Bucket=data_bucket,
        Key=key,
        Body=body.encode("utf-8"),
        ContentType="application/json",
    )

    return f"s3://{data_bucket}/{key}"


def write_error_json(
    s3_client: Any,
    data_bucket: str,
    output_prefix: str,
    error_data: dict,
) -> str:
    """Write error.json to the wait node's S3 execution prefix.

    Captures error details for failed external jobs so that pipeline error
    handlers and operators can inspect the failure reason.

    Args:
        s3_client: Boto3 S3 client.
        data_bucket: The pipeline data bucket name.
        output_prefix: The wait node's S3 execution prefix.
        error_data: The error dict containing error type, cause, and event details.

    Returns:
        The S3 URI of the written error.json file.
    """
    key = f"{output_prefix}error.json"
    body = json.dumps(error_data, default=str)

    s3_client.put_object(
        Bucket=data_bucket,
        Key=key,
        Body=body.encode("utf-8"),
        ContentType="application/json",
    )

    return f"s3://{data_bucket}/{key}"


def write_completion_buffer(
    s3_client: Any,
    data_bucket: str,
    tenant_id: str,
    event_source: str,
    job_id: str,
    event_body: dict,
) -> str:
    """Write event to S3 completion buffer for early arrivals.

    When a completion event arrives before the wait node has registered the
    pending_jobs record, the event is buffered in S3. The wait node checks
    this buffer on startup and processes any pre-existing completions.

    Args:
        s3_client: Boto3 S3 client.
        data_bucket: The pipeline data bucket name.
        tenant_id: The tenant ID for path scoping.
        event_source: The EventBridge source (e.g., "aws.mediaconvert").
        job_id: The external job identifier.
        event_body: The full EventBridge event dict to buffer.

    Returns:
        The S3 URI of the written buffer file.
    """
    key = f"completion-buffer/{tenant_id}/{event_source}/{job_id}.json"
    body = json.dumps(event_body, default=str)

    s3_client.put_object(
        Bucket=data_bucket,
        Key=key,
        Body=body.encode("utf-8"),
        ContentType="application/json",
    )

    return f"s3://{data_bucket}/{key}"
