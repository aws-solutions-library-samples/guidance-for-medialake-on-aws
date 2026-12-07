"""AsyncJobCompletionRouter — SQS batch processing handler.

Receives AWS service completion events (MediaConvert, Transcribe, Rekognition,
Bedrock) and custom media-lake.nodes events via SQS, correlates them with
pending pipeline executions, and resumes paused Step Functions via
SendTaskSuccess or SendTaskFailure.

"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key

from shared_utilities import background_middleware

# Absolute-first with a relative fallback: at Lambda runtime the entry dir is
# the package root and ``handler`` loads as a top-level module (no parent
# package), so the relative form raises ImportError. The absolute form resolves
# the sibling modules from sys.path; the relative form keeps in-package imports
# (tests / when imported as ``...async_job_router.handler``) working.
try:  # pragma: no cover - exercised by the Lambda runtime
    from boundary import validate_external_result
    from callback_adapter import adapt_webhook_callback
    from correlation import (
        FANOUT_SOURCES,
        extract_job_id,
        extract_status,
        extract_tenant_id,
        is_failure,
        is_success,
    )
    from group import aggregate_output, member_of, record_member
    from persistence import (
        write_completion_buffer,
        write_error_json,
        write_output_json,
        write_terminal_event,
    )

    from validation import validate_callback_correlation
except ImportError:  # pragma: no cover - import path for tests / package context
    from .boundary import validate_external_result
    from .callback_adapter import adapt_webhook_callback
    from .correlation import (
        FANOUT_SOURCES,
        extract_job_id,
        extract_status,
        extract_tenant_id,
        is_failure,
        is_success,
    )
    from .group import aggregate_output, member_of, record_member
    from .persistence import (
        write_completion_buffer,
        write_error_json,
        write_output_json,
        write_terminal_event,
    )
    from .validation import validate_callback_correlation

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# --- AWS clients (initialized at module level for connection reuse) ---
_dynamodb = boto3.resource("dynamodb")
_s3_client = boto3.client("s3")
_sfn_client = boto3.client("stepfunctions")

# --- Environment variables ---
# AsyncJobInfra sets PIPELINE_DATA_BUCKET (the platform-wide convention); accept
# the legacy DATA_BUCKET name too so the worker is wiring-agnostic.
_PENDING_JOBS_TABLE = os.environ.get("PENDING_JOBS_TABLE", "")
_DATA_BUCKET = os.environ.get("PIPELINE_DATA_BUCKET", "") or os.environ.get("DATA_BUCKET", "")

# --- Retry configuration for pending job lookup ---
_RETRY_DELAYS = [2, 4, 8]  # seconds: exponential backoff


@tracer.capture_method
def _get_pending_job(
    tenant_id: str, event_source: str, job_id: str, *, consistent: bool = False
) -> dict | None:
    """Look up a pending_jobs record by PK and SK.

    Args:
        tenant_id: The tenant ID for partition key construction.
        event_source: The EventBridge source (e.g., "aws.mediaconvert").
        job_id: The external job identifier.
        consistent: Use a strongly consistent read. The post-buffer re-check
            needs one (see ``_process_record``): an eventually consistent read
            can miss a record written milliseconds earlier, which is exactly
            the moment that check exists for.

    Returns:
        The DynamoDB item dict if found, else None.
    """
    table = _dynamodb.Table(_PENDING_JOBS_TABLE)
    pk = f"TENANT#{tenant_id}"
    sk = f"JOB#{event_source}#{job_id}"

    response = table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=consistent)
    return response.get("Item")


@tracer.capture_method
def _get_pending_job_with_retry(tenant_id: str, event_source: str, job_id: str) -> dict | None:
    """Look up pending_jobs record with exponential backoff retry.

    First attempt is immediate. If not found, retries 3 times with
    delays of 2s, 4s, 8s (total ~14s wait) to handle the race condition
    where the completion event arrives before the wait node registers.

    Args:
        tenant_id: The tenant ID for partition key construction.
        event_source: The EventBridge source.
        job_id: The external job identifier.

    Returns:
        The DynamoDB item dict if found after retries, else None.
    """
    # First attempt: immediate
    item = _get_pending_job(tenant_id, event_source, job_id)
    if item:
        return item

    # Retry with exponential backoff
    for delay in _RETRY_DELAYS:
        logger.info(
            "Pending job not found, retrying",
            extra={
                "tenant_id": tenant_id,
                "event_source": event_source,
                "job_id": job_id,
                "retry_delay_seconds": delay,
            },
        )
        time.sleep(delay)
        item = _get_pending_job(tenant_id, event_source, job_id)
        if item:
            return item

    return None


@tracer.capture_method
def _query_fanout_pending_jobs(tenant_id: str, event_source: str, subject_id: str) -> list[dict]:
    """Every pending row waiting on ``subject_id`` for a fan-out source.

    Waiters register ``job_id = "{subject_id}#{suffix}"``, so their sort keys share the
    prefix ``JOB#{event_source}#{subject_id}#``. Strongly consistent and paged to the
    end: a missed row is a run that stays paused until its timeout.
    """
    table = _dynamodb.Table(_PENDING_JOBS_TABLE)
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
        & Key("SK").begins_with(f"JOB#{event_source}#{subject_id}#"),
        "ConsistentRead": True,
    }
    rows: list[dict] = []
    while True:
        response = table.query(**kwargs)
        rows.extend(response.get("Items") or [])
        last = response.get("LastEvaluatedKey")
        if not last:
            return rows
        kwargs["ExclusiveStartKey"] = last


@tracer.capture_method
def _update_pending_job_status(pk: str, sk: str, new_status: str) -> None:
    """Update the status of a pending_jobs record.

    Args:
        pk: The partition key (TENANT#{tenant_id}).
        sk: The sort key (JOB#{event_source}#{job_id}).
        new_status: The new status value (completed, failed).
    """
    table = _dynamodb.Table(_PENDING_JOBS_TABLE)
    table.update_item(
        Key={"PK": pk, "SK": sk},
        UpdateExpression="SET #status = :status, #updated_at = :updated_at REMOVE GSI1PK, GSI1SK",
        ExpressionAttributeNames={
            "#status": "status",
            "#updated_at": "updated_at",
        },
        ExpressionAttributeValues={
            ":status": new_status,
            ":updated_at": datetime.now(UTC).isoformat(),
        },
    )


@tracer.capture_method
def _delete_pending_job(pk: str, sk: str) -> None:
    """Delete a pending_jobs record from DynamoDB.

    Args:
        pk: The partition key.
        sk: The sort key.
    """
    table = _dynamodb.Table(_PENDING_JOBS_TABLE)
    table.delete_item(Key={"PK": pk, "SK": sk})


@tracer.capture_method
def _send_task_success(task_token: str, payload_uri: str) -> None:
    """Call SFN SendTaskSuccess with the output payload URI.

    Args:
        task_token: The Step Functions task token.
        payload_uri: The S3 URI of the output.json file.
    """
    output = json.dumps(
        {
            "payload_uri": payload_uri,
            "status": "completed",
        }
    )
    _sfn_client.send_task_success(
        taskToken=task_token,
        output=output,
    )


@tracer.capture_method
def _send_task_failure(task_token: str, error: str, cause: str) -> None:
    """Call SFN SendTaskFailure with error details.

    Args:
        task_token: The Step Functions task token.
        error: The error code (e.g., "ExternalJobFailed").
        cause: A descriptive cause message.
    """
    _sfn_client.send_task_failure(
        taskToken=task_token,
        error=error,
        cause=cause[:256],  # SFN limits cause to 256 chars
    )


@tracer.capture_method
def _resume_group(
    tenant_id: str,
    membership: tuple[str, int],
    *,
    member: dict[str, Any],
    succeeded: bool,
    data_bucket: str,
    step_prefix: str,
) -> None:
    """Count a group member and, if it ends the group, resume the parked step once."""
    group_id, index = membership
    outcome = record_member(
        _dynamodb.Table(_PENDING_JOBS_TABLE),
        tenant_id=tenant_id,
        group_id=group_id,
        index=index,
        member=member,
        succeeded=succeeded,
    )
    logger.info(
        "ASYNC_JOB_GROUP_MEMBER_RECORDED",
        extra={"group_id": group_id, "index": index, "action": outcome.action},
    )
    if outcome.action == "fail":
        cause = (
            f"Child {index} ({member.get('child_execution_id')}) failed: "
            f"{member.get('cause') or member.get('error')}"
        )
        write_error_json(
            s3_client=_s3_client,
            data_bucket=data_bucket,
            output_prefix=step_prefix,
            error_data={
                "error": member.get("error") or "ExternalJobFailed",
                "cause": cause,
                "group_id": group_id,
                "failed_index": index,
                "failed_at": datetime.now(UTC).isoformat(),
            },
        )
        _send_task_failure(
            outcome.task_token, str(member.get("error") or "ExternalJobFailed"), cause
        )
        metrics.add_metric(name="TaskGroupFailureSent", unit=MetricUnit.Count, value=1)
    elif outcome.action == "complete":
        output_uri = write_output_json(
            s3_client=_s3_client,
            data_bucket=data_bucket,
            output_prefix=step_prefix,
            output_data=aggregate_output(outcome.group),
        )
        _send_task_success(outcome.task_token, output_uri)
        metrics.add_metric(name="TaskGroupSuccessSent", unit=MetricUnit.Count, value=1)


@tracer.capture_method
def _build_success_output(
    pending_job: dict,
    event_body: dict,  # noqa: ARG001
    terminal_event_uri: str,
) -> dict:
    """Build the output.json payload for a successful completion.

    Args:
        pending_job: The pending_jobs DynamoDB record.
        event_body: The full EventBridge event.
        terminal_event_uri: The S3 URI of the terminal_event.json.

    Returns:
        The output dict for writing to output.json.
    """
    event_source = pending_job.get("event_source", "")
    job_id = pending_job.get("job_id", "")

    # The wait node persists the upstream node's job_handle metadata under the
    # ``metadata`` attribute (see async_wait._build_pending_job_item). It carries
    # the downstream-needed fields — e.g. the MediaConvert submit node stores
    # ``source_asset_id`` there, which the proxy-finalize node reads off
    # ``job_handle.metadata`` to register the derived representation.
    job_metadata = pending_job.get("metadata", "{}")
    if isinstance(job_metadata, str):
        try:
            job_metadata = json.loads(job_metadata)
        except (json.JSONDecodeError, TypeError):
            job_metadata = {}

    submitted_request_ref = job_metadata.get("request_snapshot_uri", "")

    # Carry the real producer output location forward. The producer (e.g.
    # MediaConvert) names the artifact after the input file and may write to a
    # different bucket than the pipeline-data bucket, so the terminal event's
    # output paths are the source of truth for the finalize node — not a
    # convention-constructed key.
    output_paths = dict(job_metadata.get("output_paths", {}))
    artifact_uri = _extract_primary_output_uri(event_body)
    if artifact_uri:
        bucket, key = _split_s3_uri(artifact_uri)
        output_paths.setdefault("output_bucket", bucket)
        output_paths.setdefault("proxy_uri", artifact_uri)
        output_paths.setdefault("proxy_key", key)

    return {
        "job_handle": {
            "event_source": event_source,
            "job_id": job_id,
            "metadata": job_metadata,
        },
        "terminal_status": "COMPLETE",
        "terminal_event_ref": terminal_event_uri,
        "submitted_request_ref": submitted_request_ref,
        "output_paths": output_paths,
        "completed_at": datetime.now(UTC).isoformat(),
    }


def _build_fanout_output(
    pending_job: dict,
    event_body: dict,
    terminal_event_uri: str,
    data_bucket: str,
    output_prefix: str,
) -> dict:
    """The resumed waiter's output for a fan-out source: its own output, plus the outcome.

    A wait-for-ingest step sits between two content steps, so downstream steps must
    see what flowed INTO it (e.g. media info), not a job handle. The node writes that
    pass-through to its ``output.json`` before registering; this reads it back and
    records the completion under ``ingest``. Missing or unreadable, the output still
    names the asset so the downstream step can resolve it.
    """
    job_metadata = _parse_job_metadata(pending_job)
    detail = event_body.get("detail") or {}
    data: dict[str, Any] = {}
    try:
        response = _s3_client.get_object(Bucket=data_bucket, Key=f"{output_prefix}output.json")
        envelope = json.loads(response["Body"].read())
        if isinstance(envelope, dict) and isinstance(envelope.get("data"), dict):
            data = dict(envelope["data"])
    except Exception as exc:  # noqa: BLE001 - absence is handled, not fatal
        logger.warning(
            "Waiter output.json unreadable; resuming with the asset only",
            extra={"output_prefix": output_prefix, "error": str(exc)},
        )
    asset_id = str(detail.get("asset_id") or job_metadata.get("asset_id") or "")
    data.setdefault("asset_id", asset_id)
    data["ingest"] = {
        "status": "completed",
        "asset_id": asset_id,
        "upload_id": str(detail.get("upload_id") or ""),
        "size": detail.get("size"),
        "terminal_event_ref": terminal_event_uri,
        "completed_at": datetime.now(UTC).isoformat(),
        "waited": True,
        "resumed_by": "router",
    }
    return data


def _parse_job_metadata(pending_job: dict) -> dict:
    """Parse the pending job's ``metadata`` attribute (JSON string) to a dict."""
    job_metadata = pending_job.get("metadata", "{}")
    if isinstance(job_metadata, str):
        try:
            job_metadata = json.loads(job_metadata)
        except (json.JSONDecodeError, TypeError):
            job_metadata = {}
    return job_metadata if isinstance(job_metadata, dict) else {}


def _extract_primary_output_uri(event_body: dict) -> str:
    """Return the first ``s3://`` output path from a terminal event, if any.

    Handles the MediaConvert ``Job State Change`` shape
    (``detail.outputGroupDetails[].outputDetails[].outputFilePaths[]``);
    returns ``""`` for event shapes without output paths.
    """
    detail = event_body.get("detail", {}) if isinstance(event_body, dict) else {}
    for group in detail.get("outputGroupDetails", []) or []:
        for output in group.get("outputDetails", []) or []:
            for path in output.get("outputFilePaths", []) or []:
                if isinstance(path, str) and path.startswith("s3://"):
                    return path
    return ""


def _split_s3_uri(uri: str) -> tuple[str, str]:
    """Split ``s3://bucket/key`` into ``(bucket, key)``."""
    without_scheme = uri[len("s3://") :]
    bucket, _, key = without_scheme.partition("/")
    return bucket, key


def _reason_from_detail(detail: dict) -> str:
    """A human reason for a failure, from whichever shape the publisher used.

    Three shapes are in use across the platform and none of them is going to be
    normalised by this function's existence:

    * ``{"error": {"code": ..., "message": ...}}`` — the Models Service
      (``publishJobCompleted`` sends ``error`` as an object), which is why a naive
      string read produced nothing useful for it;
    * ``{"error": "..."}`` or ``{"cause": "..."}`` — the node and child-execution paths;
    * ``{"FailureReason": "..."}`` — Amazon Transcribe's own key, already honoured by the
      buffered-completion path in ``async_wait``;
    * ``{"errorCode": 1010, "errorMessage": "..."}`` — AWS Elemental MediaConvert's
      "Job State Change" event for ``status: ERROR``. Without it an unsupported codec,
      a corrupt file and a too-small frame all read "failed with status: ERROR".

    Returns an empty string when there is nothing to say, so the caller keeps its generic
    cause rather than appending an empty separator.
    """
    if not isinstance(detail, dict):
        return ""

    error = detail.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
        code = str(error.get("code") or "").strip()
        if message and code:
            return f"{code}: {message}"
        if message or code:
            return message or code
    elif isinstance(error, str) and error.strip():
        return error.strip()

    error_message = str(detail.get("errorMessage") or "").strip()
    if error_message:
        error_code = str(detail.get("errorCode") or "").strip()
        return f"{error_code}: {error_message}" if error_code else error_message

    for key in ("cause", "FailureReason", "failureReason"):
        value = detail.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


@tracer.capture_method
def _build_error_output(
    pending_job: dict,
    event_body: dict,  # noqa: ARG001
    status_value: str,
    terminal_event_uri: str,
) -> dict:
    """Build the error.json payload for a failed completion.

    Args:
        pending_job: The pending_jobs DynamoDB record.
        event_body: The full EventBridge event.
        status_value: The extracted status value (e.g., "ERROR").
        terminal_event_uri: The S3 URI of the terminal_event.json.

    Returns:
        The error dict for writing to error.json.
    """
    event_source = pending_job.get("event_source", "")
    job_id = pending_job.get("job_id", "")

    # Cross-service error contract: a media-lake.nodes failure
    # (child pipeline, external SFN) carries the originating error class and a
    # summary in the event detail — preserve the class so the parent step's
    # Retry/Catch semantics see the child's taxonomy (child NodeThrottledError
    # → parent retry; child permanent → parent fail-fast). A child abort is a
    # distinct class, never a generic timeout.
    detail = event_body.get("detail", {}) if isinstance(event_body, dict) else {}
    error_class = "ExternalJobFailed"
    cause = f"External job {event_source}/{job_id} failed with status: {status_value}"

    # THE PROVIDER'S OWN REASON, for any source that publishes one.
    #
    # Without this the cause is only "failed with status: failed", which is what a paused
    # execution shows an operator and what lands in the Step Functions history. That cost real
    # time: six consecutive pipeline runs died at the align stage and were mis-attributed to the
    # aligner for several of them, while the actual reason — a signing-time rejection from a
    # skewed clock offset — sat in the Models Service's own log the whole time. The transcribe
    # path already surfaced it, because it polls and reads the job record; this path did not.
    reason = _reason_from_detail(detail)
    if reason:
        cause = f"{cause} — {reason}"

    if event_source == "media-lake.nodes":
        declared_class = str(detail.get("error_class") or "")
        if declared_class:
            error_class = declared_class
        elif str(status_value).upper() == "ABORTED":
            error_class = "ChildExecutionAborted"
        summary = str(detail.get("error") or detail.get("cause") or "")
        if summary:
            cause = summary

    error_data = {
        "error": error_class,
        "cause": cause,
        "job_handle": {
            "event_source": event_source,
            "job_id": job_id,
        },
        "terminal_status": status_value,
        "terminal_event_ref": terminal_event_uri,
        "failed_at": datetime.now(UTC).isoformat(),
    }

    # Drill-through data: surface the child execution id on
    # the parent step's error.json so the UI can link to the child run.
    job_metadata = _parse_job_metadata(pending_job)
    child_execution_id = str(
        detail.get("child_execution_id") or job_metadata.get("child_execution_id") or ""
    )
    if child_execution_id:
        error_data["child_execution_id"] = child_execution_id
        error_data["child_pipeline_id"] = str(
            detail.get("child_pipeline_id") or job_metadata.get("child_pipeline_id") or ""
        )
        error_data["cause"] = f"{cause} [child_execution_id={child_execution_id}]"

    return error_data


@tracer.capture_method
def _process_record(record: dict) -> None:
    """Process a single SQS record containing an EventBridge event.

    Flow:
    1. Parse the SQS message body (EventBridge event)
    2. Extract event_source, job_id, tenant_id, status using correlation module
    3. Look up pending_jobs record in DynamoDB (with retry for race condition)
    4. If not found: buffer to S3 (early arrival)
    5. Validate correlation (tenant match, status pending, not expired)
    6. Write terminal_event.json (checkpoint BEFORE callback)
    7. If success: write output.json, call SendTaskSuccess
    8. If failure: write error.json, call SendTaskFailure
    9. If progress: log and skip
    10. Update pending_jobs status
    11. Delete pending_jobs record

    Args:
        record: A single SQS record dict from the event["Records"] array.
    """
    # Parse SQS message body (contains EventBridge event)
    body_str = record.get("body", "{}")
    # A webhook callback (WebhookReceived kind=callback) resumes like a custom
    # media-lake.nodes completion; anything else passes through untouched.
    event_body = adapt_webhook_callback(json.loads(body_str))

    # Extract correlation fields
    event_source = event_body.get("source", "")
    job_id = extract_job_id(event_body)
    tenant_id = extract_tenant_id(event_body)
    status_value = extract_status(event_body)

    if not job_id:
        logger.warning(
            "Could not extract job_id from event",
            extra={"event_source": event_source},
        )
        return

    if not tenant_id:
        logger.warning(
            "Could not extract tenant_id from event",
            extra={"event_source": event_source, "job_id": job_id},
        )
        return

    logger.info(
        "ASYNC_JOB_TERMINAL_EVENT_RECEIVED",
        extra={
            "event_source": event_source,
            "job_id": job_id,
            "tenant_id": tenant_id,
            "status": status_value,
        },
    )

    # Determine if this is a terminal event (success or failure)
    event_is_success = is_success(event_source, status_value) if status_value else False
    event_is_failure = is_failure(event_source, status_value) if status_value else False

    # Progress event (checked early) — log and skip
    if not event_is_success and not event_is_failure:
        logger.info(
            "Progress event received, skipping",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "status": status_value,
            },
        )
        metrics.add_metric(name="ProgressEventsSkipped", unit=MetricUnit.Count, value=1)
        return

    # Fan-out: a subject many runs wait on — resume every one of them.
    if event_source in FANOUT_SOURCES:
        rows = _query_fanout_pending_jobs(tenant_id, event_source, job_id)
        logger.info(
            "ASYNC_JOB_FANOUT",
            extra={"event_source": event_source, "job_id": job_id, "waiters": len(rows)},
        )
        for row in rows:
            try:
                _resume_pending_job(
                    row,
                    event_body=event_body,
                    event_source=event_source,
                    job_id=str(row.get("job_id") or job_id),
                    tenant_id=tenant_id,
                    status_value=status_value,
                    event_is_success=event_is_success,
                )
            except Exception:
                # One waiter's failure must not strand the others; the record is
                # re-raised below so SQS redelivers and the remaining rows (still
                # pending) are retried. Rows already resumed were deleted.
                logger.exception(
                    "Fan-out resume failed for one waiter",
                    extra={"event_source": event_source, "row_job_id": row.get("job_id")},
                )
                raise
        return

    # Look up pending_jobs record with retry
    pending_job = _get_pending_job_with_retry(tenant_id, event_source, job_id)

    # If not found after retries, buffer to S3 (early arrival)
    if not pending_job:
        logger.info(
            "ASYNC_JOB_PENDING_RECORD_NOT_FOUND",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "tenant_id": tenant_id,
            },
        )
        buffer_uri = write_completion_buffer(
            s3_client=_s3_client,
            data_bucket=_DATA_BUCKET,
            tenant_id=tenant_id,
            event_source=event_source,
            job_id=job_id,
            event_body=event_body,
        )
        logger.info(
            "Completion event buffered to S3",
            extra={"buffer_uri": buffer_uri},
        )
        metrics.add_metric(name="CompletionsBuffered", unit=MetricUnit.Count, value=1)

        # Close the race the buffer alone leaves open. The wait node writes its
        # pending record and THEN reads the buffer; this router reads the record
        # and THEN writes the buffer. If the node's record write lands between
        # this router's last lookup and the buffer write, the node's buffer read
        # finds nothing and this router has already given up — the step then
        # parks until its timeout with the job long finished. Observed live on
        # <dev-account> with a MediaConvert job that completed in 5 s (a 6K RED
        # sample decoded to a 3.6 s ProRes mezzanine): the frames job's wait
        # state caught its buffer, the proxy job's did not. A write-then-read
        # on BOTH sides guarantees at least one of them sees the other; the read
        # must be strongly consistent or it can still miss the record.
        pending_job = _get_pending_job(tenant_id, event_source, job_id, consistent=True)
        if not pending_job:
            return
        logger.info(
            "ASYNC_JOB_PENDING_RECORD_FOUND_AFTER_BUFFER",
            extra={"event_source": event_source, "job_id": job_id, "tenant_id": tenant_id},
        )
        metrics.add_metric(name="CompletionsRecoveredAfterBuffer", unit=MetricUnit.Count, value=1)
        # Fall through: redeem the token now. A concurrent redemption by the wait
        # node's own buffer check is harmless — the second SendTask* call is
        # rejected with TaskTimedOut/TaskDoesNotExist, which is handled below.

    _resume_pending_job(
        pending_job,
        event_body=event_body,
        event_source=event_source,
        job_id=job_id,
        tenant_id=tenant_id,
        status_value=status_value,
        event_is_success=event_is_success,
    )


def _resume_pending_job(
    pending_job: dict,
    *,
    event_body: dict,
    event_source: str,
    job_id: str,
    tenant_id: str,
    status_value: str | None,
    event_is_success: bool,
) -> None:
    """Steps 5-11 for ONE pending row: validate, checkpoint, callback, clean up.

    ``job_id`` is the row's own job id (for a fan-out source, the full
    ``{correlation id}#{suffix}``, not the event's correlation id).
    """
    # Validate correlation
    validation_result = validate_callback_correlation(
        event_tenant_id=tenant_id,
        pending_job=pending_job,
    )

    if not validation_result.is_valid:
        logger.warning(
            "Correlation validation failed",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "reason": validation_result.reason,
            },
        )
        metrics.add_metric(name="ValidationFailures", unit=MetricUnit.Count, value=1)
        return

    # Extract pending job fields
    pk = pending_job["PK"]
    sk = pending_job["SK"]
    task_token = pending_job["task_token"]
    output_prefix = pending_job.get("output_prefix", "")
    data_bucket = pending_job.get("data_bucket", _DATA_BUCKET)
    # A member of a job group (invoke-pipeline wait_all): its documents go under its
    # own children/{index}/ prefix, and the GROUP record decides when the step resumes.
    membership = member_of(_parse_job_metadata(pending_job))
    step_prefix = output_prefix
    if membership is not None:
        output_prefix = f"{output_prefix}children/{membership[1]}/"

    # Write terminal_event.json (checkpoint BEFORE callback)
    terminal_event_uri = write_terminal_event(
        s3_client=_s3_client,
        data_bucket=data_bucket,
        output_prefix=output_prefix,
        event_detail=event_body,
    )

    logger.info(
        "ASYNC_JOB_TERMINAL_EVENT_PERSISTED",
        extra={
            "event_source": event_source,
            "job_id": job_id,
            "terminal_event_uri": terminal_event_uri,
        },
    )

    # Handle success or failure
    try:
        if event_is_success:
            # Boundary validation: a media-lake.nodes
            # completion carrying an external machine's output is UNTRUSTED —
            # validate before it enters the node output contract. Invalid
            # results fail the step as NodeContractError; the raw result never
            # propagates downstream.
            external_result: dict | None = None
            job_metadata = _parse_job_metadata(pending_job)
            if event_source == "media-lake.nodes" and job_metadata.get("validate_output"):
                raw_output = (event_body.get("detail") or {}).get("output")
                boundary = validate_external_result(raw_output)
                if not boundary.is_valid:
                    error_data = {
                        "error": "NodeContractError",
                        "cause": f"External result rejected at boundary: {boundary.reason}",
                        "job_handle": {"event_source": event_source, "job_id": job_id},
                        "terminal_status": "BOUNDARY_REJECTED",
                        "terminal_event_ref": terminal_event_uri,
                        "failed_at": datetime.now(UTC).isoformat(),
                    }
                    write_error_json(
                        s3_client=_s3_client,
                        data_bucket=data_bucket,
                        output_prefix=output_prefix,
                        error_data=error_data,
                    )
                    _send_task_failure(task_token, "NodeContractError", error_data["cause"])
                    _update_pending_job_status(pk, sk, "failed")
                    _delete_pending_job(pk, sk)
                    metrics.add_metric(name="BoundaryRejections", unit=MetricUnit.Count, value=1)
                    return
                external_result = boundary.result
                if boundary.stripped_keys:
                    logger.warning(
                        "External result carried reserved envelope keys — stripped",
                        extra={
                            "job_id": job_id,
                            "stripped_keys": boundary.stripped_keys,
                        },
                    )

            # Build and write output.json
            if event_source in FANOUT_SOURCES:
                output_data = _build_fanout_output(
                    pending_job, event_body, terminal_event_uri, data_bucket, output_prefix
                )
            else:
                output_data = _build_success_output(pending_job, event_body, terminal_event_uri)
            if external_result is not None:
                output_data["external_result"] = external_result
            output_uri = write_output_json(
                s3_client=_s3_client,
                data_bucket=data_bucket,
                output_prefix=output_prefix,
                output_data=output_data,
            )

            if membership is not None:
                _resume_group(
                    tenant_id,
                    membership,
                    member={
                        "status": "completed",
                        "child_execution_id": job_id,
                        "output_uri": output_uri,
                    },
                    succeeded=True,
                    data_bucket=data_bucket,
                    step_prefix=step_prefix,
                )
            else:
                # Call SendTaskSuccess
                _send_task_success(task_token, output_uri)

            # Update status
            _update_pending_job_status(pk, sk, "completed")

            logger.info(
                "ASYNC_JOB_CALLBACK_SENT",
                extra={
                    "event_source": event_source,
                    "job_id": job_id,
                    "callback_type": "success",
                    "output_uri": output_uri,
                },
            )
            metrics.add_metric(name="TaskSuccessSent", unit=MetricUnit.Count, value=1)

        else:
            # Build and write error.json
            error_data = _build_error_output(
                pending_job, event_body, status_value or "UNKNOWN", terminal_event_uri
            )
            error_uri = write_error_json(
                s3_client=_s3_client,
                data_bucket=data_bucket,
                output_prefix=output_prefix,
                error_data=error_data,
            )

            # Call SendTaskFailure — the error name carries the mapped class
            # (child failures propagate class-preserved so the
            # parent step's Retry/Catch blocks match on the child's taxonomy).
            error_cause = error_data.get("cause", "External job failed")
            if membership is not None:
                _resume_group(
                    tenant_id,
                    membership,
                    member={
                        "status": str(status_value or "failed").lower(),
                        "child_execution_id": job_id,
                        "error": str(error_data.get("error", "ExternalJobFailed")),
                        "cause": str(error_cause)[:500],
                        "error_uri": error_uri,
                    },
                    succeeded=False,
                    data_bucket=data_bucket,
                    step_prefix=step_prefix,
                )
            else:
                _send_task_failure(
                    task_token, error_data.get("error", "ExternalJobFailed"), error_cause
                )

            # Update status
            _update_pending_job_status(pk, sk, "failed")

            logger.info(
                "ASYNC_JOB_CALLBACK_SENT",
                extra={
                    "event_source": event_source,
                    "job_id": job_id,
                    "callback_type": "failure",
                    "error_uri": error_uri,
                },
            )
            metrics.add_metric(name="TaskFailureSent", unit=MetricUnit.Count, value=1)

    except _sfn_client.exceptions.TaskTimedOut:
        # Handle expired task tokens gracefully
        logger.warning(
            "Task token expired (TaskTimedOut), deleting stale record",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "task_token_prefix": task_token[:20] + "...",
            },
        )
        _delete_pending_job(pk, sk)
        metrics.add_metric(name="ExpiredTokensHandled", unit=MetricUnit.Count, value=1)
        return

    except _sfn_client.exceptions.TaskDoesNotExist:
        # Handle task that no longer exists
        logger.warning(
            "Task does not exist (TaskDoesNotExist), deleting stale record",
            extra={
                "event_source": event_source,
                "job_id": job_id,
            },
        )
        _delete_pending_job(pk, sk)
        metrics.add_metric(name="ExpiredTokensHandled", unit=MetricUnit.Count, value=1)
        return

    # Delete pending_jobs record
    _delete_pending_job(pk, sk)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Process SQS batch of completion events.

    Each SQS record contains an EventBridge event routed from the completion
    queue. Records are processed independently — failures are reported via
    batchItemFailures for SQS partial batch response.

    Args:
        event: The SQS event containing Records array.
        context: Lambda context (unused).

    Returns:
        Dict with batchItemFailures for partial batch response.
    """
    records = event.get("Records", [])
    batch_item_failures: list[dict[str, str]] = []

    logger.info(
        "Processing completion event batch",
        extra={"record_count": len(records)},
    )

    for record in records:
        message_id = record.get("messageId", "")
        try:
            _process_record(record)
        except Exception:
            logger.exception(
                "Failed to process completion record",
                extra={"message_id": message_id},
            )
            batch_item_failures.append({"itemIdentifier": message_id})

    metrics.add_metric(
        name="BatchItemFailures", unit=MetricUnit.Count, value=len(batch_item_failures)
    )
    metrics.add_metric(
        name="RecordsProcessed",
        unit=MetricUnit.Count,
        value=len(records) - len(batch_item_failures),
    )

    logger.info(
        "Completion event batch processing complete",
        extra={
            "total_records": len(records),
            "failures": len(batch_item_failures),
        },
    )

    return {"batchItemFailures": batch_item_failures}
