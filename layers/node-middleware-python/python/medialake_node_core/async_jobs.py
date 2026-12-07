"""Generalized async-job submission — the submit-park-resume pattern.

Any node can adopt the external-async pattern with this module: submit work
to an external system, register a pending-job record, and *park* the Step
Functions execution on its task token. The platform then resumes the exact
step when the external system finishes — or fails it loudly on timeout.

The lifecycle
-------------

1. **Submit** — the node (declared with ``execution_pattern: "task_token"``
   in its manifest so the SFN generator emits a ``.waitForTaskToken`` Task
   state) starts the external work (e.g. an AWS service job, a webhook'd
   third-party job, a child pipeline) and calls::

       from medialake_node_core.async_jobs import submit_async_job

       submit_async_job(
           ctx,                       # NodeContext (carries ctx.task_token)
           job_type="media-lake.nodes",   # the completion event source
           external_ref=job_id,           # the id the completion correlates on
           timeout_s=3600,
           metadata={"anything": "the completion path needs"},
       )

2. **Park** — the node handler returns normally; because the state is a
   ``.waitForTaskToken`` Task, Step Functions ignores the Lambda return and
   pauses on the stored task token.

3. **Resume** — a completion event (EventBridge source == ``job_type``,
   correlating id == ``external_ref``) reaches the AsyncJobCompletionRouter
   (``backend/src/pipelines/workers/async_job_router``), which looks up the
   pending-job record, writes ``terminal_event.json`` / ``output.json`` (or
   ``error.json``) under the node's execution prefix, and calls
   ``SendTaskSuccess`` / ``SendTaskFailure`` on the stored token.

4. **Sweep** — the Stale Job Sweeper
   (``backend/src/pipelines/workers/stale_job_sweeper``) fails any job whose
   ``timeout_at`` passed via ``SendTaskFailure`` (conditional
   ``pending → timed_out`` transition, so a completion racing the sweep is
   resolved exactly once) and heartbeats still-active tokens.

Completion event sources
------------------------

``job_type`` must be a source the router correlates (see
``async_job_router/correlation.py``): ``aws.mediaconvert``,
``aws.transcribe``, ``aws.rekognition``, ``aws.bedrock``, or the custom
``media-lake.nodes`` source. Custom completions are published to the app
bus as ``NodeExternalJobCompleted`` with
``detail = {event_source, job_id, tenant_id, status, ...}`` (the
``POST /pipelines/async-jobs/{event_source}/{job_id}/complete`` webhook
does exactly this).

Record shape (pending-jobs table)
---------------------------------

Matches ``node_middleware.async_wait._build_pending_job_item`` and what the
router/sweeper consume::

    PK       TENANT#{tenant_id}
    SK       JOB#{event_source}#{job_id}
    GSI1PK   STATUS#pending          (removed on terminal transition)
    GSI1SK   timeout_at              (epoch seconds — sweeper range scans)
    + task_token, tenant_id, event_source, job_id, pipeline_id,
      execution_id, instance_id, node_run_id, correlation_id, data_bucket,
      execution_prefix, output_prefix, timeout_at, status, created_at,
      metadata (JSON string)

Idempotency: the write is conditional (``attribute_not_exists(PK)`` scoped
by the full key) — a duplicate submit for the same
``(tenant, event_source, external_ref)`` raises
:class:`DuplicateAsyncJobError` instead of clobbering the first record's
task token (NFR-P2-4/6).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

__all__ = [
    "GROUP_FAILURE_POLICIES",
    "AsyncJobRegistration",
    "CallbackUnavailableError",
    "DuplicateAsyncJobError",
    "MissingTaskTokenError",
    "build_pending_job_item",
    "cancel_async_job",
    "register_async_job_group",
    "submit_async_job",
]

#: How a job group ends when a member fails. ``fail_fast``: the first failure fails
#: the step. ``wait_for_all``: every member finishes, and the step succeeds with the
#: failures listed in its output.
GROUP_FAILURE_POLICIES = ("fail_fast", "wait_for_all")

#: Default pending-jobs table name (overridden by the PENDING_JOBS_TABLE env var).
_DEFAULT_TABLE = "pending-jobs"


class MissingTaskTokenError(ValueError):
    """The context has no SFN task token — the node is not a task_token node.

    Only nodes declared with ``execution_pattern: "task_token"`` in their
    manifest run under ``.waitForTaskToken`` and receive a token to park on.
    """


class DuplicateAsyncJobError(RuntimeError):
    """A pending job already exists for this (tenant, job_type, external_ref).

    Duplicate submits are conditional-write deduped: the first registration's
    task token wins; retries of the same node run should treat this as
    already-registered success.
    """


@dataclass
class AsyncJobRegistration:
    """Return value of :func:`submit_async_job` — the registered identity."""

    event_source: str
    job_id: str
    timeout_at: int
    table_name: str
    #: With ``callback=True``: the single-use URL that resumes this step. Hand it to
    #: the external system; a POST of ``{"status": ..., "output": {...}}`` completes
    #: the job (``"error"`` for a failure). Expires with the job.
    callback_url: str | None = None
    #: With ``callback_signed=True``: the Standard Webhooks secret the external
    #: system must sign with. Returned once; never logged or stored by the platform
    #: outside Secrets Manager.
    callback_secret: str | None = None


class CallbackUnavailableError(RuntimeError):
    """The webhooks service could not mint a callback URL for this job."""


#: Callback URLs are capped at the webhooks service's maximum lifetime.
_MAX_CALLBACK_TTL_S = 7 * 86400
_MIN_CALLBACK_TTL_S = 60


def _mint_callback(
    ctx: Any, *, job_type: str, external_ref: str, timeout_s: int, signed: bool
) -> tuple[str, str | None]:
    """POST /webhooks/callbacks over the node's SigV4 client. Returns (url, secret)."""
    from medialake_node_core.service_urls import service_url

    http = getattr(ctx, "http", None)
    if http is None:
        raise CallbackUnavailableError("node context has no platform HTTP client")
    ttl = max(_MIN_CALLBACK_TTL_S, min(int(timeout_s), _MAX_CALLBACK_TTL_S))
    response = http.post(
        service_url("webhooks", "callbacks"),
        json={
            "eventSource": job_type,
            "jobId": external_ref,
            "expiresInSeconds": ttl,
            "signed": signed,
            "description": f"callback for {getattr(ctx, 'instance_id', '')}",
        },
    )
    status = getattr(response, "status_code", None)
    if status not in (200, 201):
        raise CallbackUnavailableError(f"webhooks callback mint failed with HTTP {status}")
    payload = response.json()
    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    url = data.get("url") if isinstance(data, dict) else None
    if not url:
        raise CallbackUnavailableError("webhooks callback response had no url")
    secret = (data.get("revealedSecrets") or {}).get("signing") if signed else None
    # The URL is a bearer credential (anyone holding it resumes the step) and the
    # mint response above was just recorded for the step's Calls tab. Scrub it
    # there, and from every call recorded later in this invocation.
    from medialake_node_core import call_recorder

    call_recorder.redact(str(url), "<callback url>")
    if secret:
        call_recorder.redact(str(secret), "<callback signing secret>")
    return str(url), secret


def build_pending_job_item(
    *,
    tenant_id: str,
    event_source: str,
    job_id: str,
    task_token: str,
    pipeline_id: str,
    execution_id: str,
    instance_id: str,
    node_run_id: str,
    correlation_id: str,
    data_bucket: str,
    execution_prefix: str,
    timeout_s: int,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the DynamoDB (client-format) item for the pending-jobs table.

    Key schema (matches the router's lookup and the sweeper's GSI1 scan)::

        PK: TENANT#{tenant_id}
        SK: JOB#{event_source}#{job_id}
        GSI1PK: STATUS#pending
        GSI1SK: timeout_at (epoch number)
    """
    timeout_at = int(time.time()) + int(timeout_s)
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
        "node_run_id": {"S": node_run_id},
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


def submit_async_job(
    ctx: Any,
    job_type: str,
    external_ref: str,
    timeout_s: int,
    *,
    metadata: dict[str, Any] | None = None,
    dynamodb_client: Any = None,
    table_name: str | None = None,
    callback: bool = False,
    callback_signed: bool = False,
) -> AsyncJobRegistration:
    """Register external work and park this step on its task token.

    Writes the pending-job record the AsyncJobCompletionRouter resumes and
    the Stale Job Sweeper enforces. See the module docstring for the full
    submit-park-resume lifecycle.

    Args:
        ctx: The :class:`~medialake_node_core.context.NodeContext` of the
            running node. Must carry a non-empty ``task_token`` (i.e. the
            node's manifest declares ``execution_pattern: "task_token"``).
        job_type: The EventBridge completion source to correlate on
            (``"media-lake.nodes"`` for custom completions, or an AWS
            service source like ``"aws.mediaconvert"``).
        external_ref: The external system's job identifier — the completion
            event must carry the same id on its correlation path.
        timeout_s: Seconds until the sweeper fails the job with
            ``NodeTimeoutError`` semantics if no completion arrives.
        metadata: Optional JSON-serialisable dict stored on the record and
            surfaced to the resumed step under ``job_handle.metadata``.
        dynamodb_client: Injectable boto3 DynamoDB *client* (tests).
        table_name: Override the PENDING_JOBS_TABLE env var (tests).
        callback: Also mint a single-use callback URL (``registration.callback_url``)
            that resumes this step when the external system POSTs to it. Only for
            ``job_type="media-lake.nodes"``. Minted BEFORE the pending record is
            written, so a mint failure leaves nothing parked.
        callback_signed: Require the callback to carry a Standard Webhooks signature;
            the secret is returned once as ``registration.callback_secret``.

    Returns:
        The :class:`AsyncJobRegistration` identity.

    Raises:
        MissingTaskTokenError: ``ctx.task_token`` is empty.
        ValueError: ``job_type`` / ``external_ref`` empty or ``timeout_s <= 0``.
        DuplicateAsyncJobError: A pending record already exists for this key.
    """
    task_token = str(getattr(ctx, "task_token", "") or "")
    if not task_token:
        msg = (
            "submit_async_job requires a task token — declare the node with "
            'execution_pattern: "task_token" so SFN parks on .waitForTaskToken'
        )
        raise MissingTaskTokenError(msg)
    if not job_type or not external_ref:
        msg = "submit_async_job requires non-empty job_type and external_ref"
        raise ValueError(msg)
    if int(timeout_s) <= 0:
        msg = f"timeout_s must be positive, got {timeout_s}"
        raise ValueError(msg)

    import os

    resolved_table = table_name or os.environ.get("PENDING_JOBS_TABLE", _DEFAULT_TABLE)

    if dynamodb_client is None:
        import boto3

        dynamodb_client = boto3.client("dynamodb")

    callback_url: str | None = None
    callback_secret: str | None = None
    if callback:
        if job_type != "media-lake.nodes":
            msg = "callback URLs resume only job_type='media-lake.nodes'"
            raise ValueError(msg)
        callback_url, callback_secret = _mint_callback(
            ctx,
            job_type=job_type,
            external_ref=external_ref,
            timeout_s=timeout_s,
            signed=callback_signed,
        )

    item = build_pending_job_item(
        tenant_id=ctx.tenant_id,
        event_source=job_type,
        job_id=external_ref,
        task_token=task_token,
        pipeline_id=ctx.pipeline_id,
        execution_id=ctx.execution_id,
        instance_id=ctx.instance_id,
        node_run_id=getattr(ctx, "node_run_id", "") or "",
        correlation_id=getattr(ctx, "correlation_id", "") or "",
        data_bucket=ctx.data_bucket,
        execution_prefix=ctx.execution_prefix,
        timeout_s=timeout_s,
        metadata=metadata,
    )

    try:
        dynamodb_client.put_item(
            TableName=resolved_table,
            Item=item,
            ConditionExpression="attribute_not_exists(PK)",
        )
    except Exception as exc:
        code = (
            getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if hasattr(exc, "response")
            else ""
        )
        if code == "ConditionalCheckFailedException":
            raise DuplicateAsyncJobError(
                f"Pending job already registered: {job_type}/{external_ref}"
            ) from exc
        raise

    log = getattr(ctx, "logger", None)
    if log is not None:
        log.info(
            "Async job registered — step parked on task token",
            extra={
                "event_source": job_type,
                "job_id": external_ref,
                "timeout_s": timeout_s,
                "table": resolved_table,
            },
        )

    return AsyncJobRegistration(
        event_source=job_type,
        job_id=external_ref,
        timeout_at=int(item["timeout_at"]["N"]),
        table_name=resolved_table,
        callback_url=callback_url,
        callback_secret=callback_secret,
    )


def cancel_async_job(
    ctx: Any,
    registration: AsyncJobRegistration,
    *,
    reason: str,
    dynamodb_client: Any = None,
) -> bool:
    """Mark a registered job ``cancelled`` so nothing can resume it.

    For a node that registered a wait and then could not start the work it waits
    for (a callback URL it failed to deliver). The completion router accepts only
    ``pending`` records (``async_job_router.validation``), so a cancelled record
    makes its callback URL inert, and the sweeper no longer sees it (``GSI1PK`` is
    removed). The transition is conditional on ``pending``: a completion that won
    the race is left alone.

    Returns:
        ``True`` when this call cancelled the record, ``False`` when it was no
        longer pending.
    """
    if dynamodb_client is None:
        import boto3

        dynamodb_client = boto3.client("dynamodb")
    try:
        dynamodb_client.update_item(
            TableName=registration.table_name,
            Key={
                "PK": {"S": f"TENANT#{ctx.tenant_id}"},
                "SK": {"S": f"JOB#{registration.event_source}#{registration.job_id}"},
            },
            UpdateExpression=(
                "SET #status = :cancelled, #updated_at = :now, #reason = :reason "
                "REMOVE GSI1PK, GSI1SK"
            ),
            ConditionExpression="#status = :pending",
            ExpressionAttributeNames={
                "#status": "status",
                "#updated_at": "updated_at",
                "#reason": "cancel_reason",
            },
            ExpressionAttributeValues={
                ":cancelled": {"S": "cancelled"},
                ":pending": {"S": "pending"},
                ":now": {"S": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                ":reason": {"S": str(reason)[:256]},
            },
        )
    except Exception as exc:
        code = (
            getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if hasattr(exc, "response")
            else ""
        )
        if code == "ConditionalCheckFailedException":
            return False
        raise
    return True


def register_async_job_group(
    ctx: Any,
    *,
    group_id: str,
    size: int,
    failure_policy: str,
    timeout_s: int,
    dynamodb_client: Any = None,
    table_name: str | None = None,
) -> bool:
    """Park this step until ``size`` member jobs have all finished (one task token, N jobs).

    Writes a ``GROUP#{group_id}`` record holding the task token; the node then registers
    each member with :func:`submit_async_job`, its metadata carrying ``group_id`` and
    ``group_index``, BEFORE starting any member's work, so no completion can arrive
    before its record. The completion router counts members off the group record
    (each index once, conditionally) and resumes the step once: success when the last
    member finishes, or failure on the first failed member under ``fail_fast``.

    Returns ``False`` when the group already exists (a duplicate invocation of the same
    attempt): its members are registered and started already.
    """
    task_token = str(getattr(ctx, "task_token", "") or "")
    if not task_token:
        raise MissingTaskTokenError("register_async_job_group requires a task token")
    if size < 1:
        raise ValueError(f"a job group needs at least one member, got {size}")
    if failure_policy not in GROUP_FAILURE_POLICIES:
        raise ValueError(f"failure_policy must be one of {GROUP_FAILURE_POLICIES}")
    import os

    resolved_table = table_name or os.environ.get("PENDING_JOBS_TABLE", _DEFAULT_TABLE)
    if dynamodb_client is None:
        import boto3

        dynamodb_client = boto3.client("dynamodb")
    timeout_at = int(time.time()) + int(timeout_s)
    item = {
        "PK": {"S": f"TENANT#{ctx.tenant_id}"},
        "SK": {"S": f"GROUP#{group_id}"},
        "entity_type": {"S": "job_group"},
        "group_id": {"S": group_id},
        "task_token": {"S": task_token},
        "tenant_id": {"S": ctx.tenant_id},
        "pipeline_id": {"S": ctx.pipeline_id},
        "execution_id": {"S": ctx.execution_id},
        "instance_id": {"S": ctx.instance_id},
        "data_bucket": {"S": ctx.data_bucket},
        "output_prefix": {"S": f"{ctx.execution_prefix}nodes/{ctx.instance_id}/"},
        "size": {"N": str(int(size))},
        "done_count": {"N": "0"},
        "failed_count": {"N": "0"},
        "members": {"M": {}},
        "failure_policy": {"S": failure_policy},
        "status": {"S": "pending"},
        # The table's TTL attribute: an expired group goes away. Its members time out
        # through the sweeper like any job, which fails the step.
        "timeout_at": {"N": str(timeout_at)},
        "created_at": {"S": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
    }
    try:
        dynamodb_client.put_item(
            TableName=resolved_table, Item=item, ConditionExpression="attribute_not_exists(PK)"
        )
    except Exception as exc:
        code = (
            getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if hasattr(exc, "response")
            else ""
        )
        if code == "ConditionalCheckFailedException":
            return False
        raise
    return True
