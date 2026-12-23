"""wait-for-ingest: pause a run until the subject asset's upload has fully landed.

A connector that ingests from the first part of a multipart upload (S3 connector
with ``partIngest``) registers the asset in a ``receiving`` state and announces it
with ``ObjectIngestStarted``. A pipeline can start there, run what works on a partial
object (media info on the first part), then park on this node until the connector
reports ``ObjectIngestCompleted``. Everything after this node sees a complete object.

How the wait works:

1. Read the asset's state. Already complete (an ordinary upload, or the upload
   finished before this step ran): resume at once, no wait registered.
2. Otherwise write this step's output (the upstream data passed through, plus
   ``ingest.status = waiting``), then register a pending job with the async job
   router under ``media-lake.connectors`` and ``job_id = {asset}#{execution}#{step}``.
   The router resumes EVERY run waiting on the asset when the event arrives (fan-out),
   reading that output back and marking ``ingest.status = completed``.
3. Read the state again. The upload may have completed between steps 1 and 2, in
   which case the event has already passed the router; resume here instead. If both
   resume, the second ``SendTaskSuccess`` is rejected and ignored.

An aborted upload deletes the asset's bytes: the router fails waiting runs on
``ObjectIngestAborted``, and this node fails a run that finds the asset gone.

The output is the upstream data, unchanged, plus ``ingest``. It is deliberately not
a job handle: the step behind it (e.g. mediaconvert-submit) must take its submit leg.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from medialake_node_core.service_errors import ServiceCallError, ServiceRefusedError
from node_middleware import NodeContext, NodeContractError, NodeInput, NodeOutput, node_handler
from node_middleware.async_wait import _get_dynamodb_client, _get_sfn_client, register_job_wait

EVENT_SOURCE = "media-lake.connectors"
DEFAULT_TIMEOUT_SECONDS = 21600

#: Location states that mean the upload is still arriving.
_RECEIVING = "receiving"
#: Location states that are not bytes at all.
_GONE = frozenset({"deleted", "missing", "purged"})


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _asset_id(ctx: NodeContext, data: dict[str, Any]) -> str:
    """The asset to wait for: the run's subject, else one named upstream."""
    configured = str((ctx.config or {}).get("asset_id") or "").strip()
    if configured:
        return configured
    subjects = list(getattr(ctx, "subject_asset_ids", None) or [])
    if len(subjects) > 1:
        raise NodeContractError(
            f"wait-for-ingest waits on ONE asset but this execution carries {len(subjects)}"
        )
    if subjects:
        return str(subjects[0])
    for key in ("asset_id", "assetId", "source_asset_id"):
        if data.get(key):
            return str(data[key])
    raise NodeContractError(
        "wait-for-ingest: no asset to wait for. The run has no subject asset and the "
        "upstream data names none; set asset_id or start the run from a connector trigger."
    )


def ingest_state(ctx: NodeContext, asset_id: str) -> str:
    """``receiving``, ``complete``, ``gone`` or ``unknown`` for the asset's bytes.

    ``receiving`` while any location of the asset is still being uploaded. ``gone``
    when the asset no longer exists or holds no live location (an aborted upload).
    ``unknown`` when the Asset Service cannot be read: that keeps the run waiting for
    the event (or its timeout) rather than resuming a run against a guess.
    """
    try:
        representations = ctx.assets.list_representations(asset_id)
    except ServiceCallError as exc:
        if isinstance(exc, ServiceRefusedError) and exc.status_code == 404:
            return "gone"
        if ctx.logger:
            ctx.logger.warning(
                "Asset state unreadable", extra={"asset_id": asset_id, "error": str(exc)}
            )
        return "unknown"
    statuses: list[str] = []
    for rep in representations:
        for component in rep.get("components") or []:
            for location in component.get("locations") or []:
                status = location.get("storageStatus") or location.get("storage_status")
                statuses.append(str(status or "available"))
    if any(s == _RECEIVING for s in statuses):
        return "receiving"
    if not statuses or all(s in _GONE for s in statuses):
        return "gone"
    return "complete"


def _envelope(ctx: NodeContext, data: dict[str, Any]) -> bytes:
    return json.dumps(
        {"data": data, "source_instance_id": ctx.instance_id, "source_handle": "", "artifacts": {}},
        default=str,
    ).encode("utf-8")


def _resume(ctx: NodeContext, data: dict[str, Any], *, registered_job_id: str | None) -> None:
    """Complete the wait from here: write the output, then redeem the task token."""
    output_uri = ctx.s3.node_output_uri(ctx.instance_id)
    ctx.s3.put_bytes(output_uri, _envelope(ctx, data), "application/json")
    sfn = _get_sfn_client()
    try:
        sfn.send_task_success(
            taskToken=ctx.task_token,
            output=json.dumps({"payload_uri": output_uri, "status": "completed"}),
        )
    except (
        sfn.exceptions.TaskTimedOut,
        sfn.exceptions.TaskDoesNotExist,
        sfn.exceptions.InvalidToken,
    ):
        # The router redeemed it first (the completion event raced this check).
        if ctx.logger:
            ctx.logger.info("Task token already redeemed; the router resumed this run")
    if registered_job_id:
        _delete_registration(ctx, registered_job_id)


def _delete_registration(ctx: NodeContext, job_id: str) -> None:
    """Best effort: a leftover row is resumed-and-dropped by the router or the sweeper."""
    try:
        _get_dynamodb_client().delete_item(
            TableName=os.environ.get("PENDING_JOBS_TABLE", "pending-jobs"),
            Key={
                "PK": {"S": f"TENANT#{ctx.tenant_id}"},
                "SK": {"S": f"JOB#{EVENT_SOURCE}#{job_id}"},
            },
        )
    except Exception as exc:  # noqa: BLE001 - cleanup only
        if ctx.logger:
            ctx.logger.warning(
                "Pending row not deleted", extra={"job_id": job_id, "error": str(exc)}
            )


def _gone(asset_id: str) -> NodeContractError:
    return NodeContractError(
        f"wait-for-ingest: asset {asset_id} has no bytes to wait for; its upload was "
        "aborted or the asset was deleted"
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Pass the upstream data through once the subject asset's upload is complete."""
    if not getattr(ctx, "task_token", ""):
        raise NodeContractError(
            "wait-for-ingest requires a Step Functions task token; the node must run as "
            "execution_pattern 'task_token'"
        )
    data = dict(inputs.data or {})
    asset_id = _asset_id(ctx, data)
    log = ctx.logger

    state = ingest_state(ctx, asset_id)
    if state == "gone":
        raise _gone(asset_id)
    if state == "complete":
        data["ingest"] = {
            "status": "completed",
            "asset_id": asset_id,
            "waited": False,
            "completed_at": _now(),
            "resumed_by": "node",
        }
        _resume(ctx, data, registered_job_id=None)
        if log:
            log.info("Upload already complete; not waiting", extra={"asset_id": asset_id})
        return NodeOutput(data=data)

    # Write the pass-through BEFORE registering: the router reads it back when it
    # resumes this run, and may do so the moment the row exists.
    data["ingest"] = {"status": "waiting", "asset_id": asset_id, "since": _now()}
    ctx.s3.put_bytes(
        ctx.s3.node_output_uri(ctx.instance_id), _envelope(ctx, data), "application/json"
    )
    job_id = f"{asset_id}#{ctx.execution_id}#{ctx.instance_id}"
    timeout = int((ctx.config or {}).get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
    register_job_wait(
        ctx,
        event_source=EVENT_SOURCE,
        job_id=job_id,
        timeout_seconds=timeout,
        metadata={"asset_id": asset_id},
    )

    # The completion event may have passed the router before the row existed.
    state = ingest_state(ctx, asset_id)
    if state == "gone":
        _delete_registration(ctx, job_id)
        raise _gone(asset_id)
    if state == "complete":
        data["ingest"] = {
            "status": "completed",
            "asset_id": asset_id,
            "waited": False,
            "completed_at": _now(),
            "resumed_by": "node",
        }
        _resume(ctx, data, registered_job_id=job_id)
        return NodeOutput(data=data)

    if log:
        log.info(
            "Waiting for the upload to complete",
            extra={"asset_id": asset_id, "job_id": job_id, "timeout_seconds": timeout},
        )
    return NodeOutput(data=data)
