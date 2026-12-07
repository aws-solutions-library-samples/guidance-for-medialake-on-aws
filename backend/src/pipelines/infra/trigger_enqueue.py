"""Start-path convergence — enqueue every execution start through the trigger worker.

**No API handler calls ``sfn:StartExecution``**. Manual
triggers, re-runs, bulk re-runs, and run-group launches all validate in the
API and then enqueue an EventBridge-shaped ``PipelineTriggerRequested``
message onto the pipeline's trigger SQS queue — the same queue EventBridge
rules deliver to — so the per-pipeline trigger worker is the single place
executions are born (subject-asset stamping, ``run_group_id`` /
``test_input_source`` ownership, variable resolution can never diverge
between manual and event paths).

The message body matches what the trigger worker already consumes from
EventBridge rules::

    {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": {
            "tenant_id": "...",
            "pipeline_id": "...",
            # optional start directives owned by this path:
            "execution_name": "...",            # pre-minted, deterministic dedup
            "state_machine_arn_override": "...", # pinned version ARN (re-run as-ran / run-group freeze)
            "run_group_id": "...",
            "test_input_source": "...",
            "re_driven_from": "...",
            "envelope": {...},                   # the canonical trigger-output/3 envelope
            "input_subjects": [{"kind": "asset", "assetId": ...}],
        }
    }

"""

from __future__ import annotations

import json
from typing import Any

import boto3
from aws_lambda_powertools import Logger

from shared_utilities.trigger_envelope import OriginKind, build_envelope

logger = Logger(child=True)

_sqs_client = None
_s3_client = None


def _get_sqs_client():
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


def _get_s3_client():
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


class TriggerEnqueueError(Exception):
    """The pipeline has no trigger queue to enqueue through."""


def resolve_trigger_queue_url(pipeline: Any) -> str | None:
    """Resolve the pipeline's main trigger SQS queue URL from its ARNs.

    The provisioner records the trigger queue in TWO places (both consulted):
    1. ``sqs_queue_arns[{name}] = arn`` — the plural dict, main queue named
       ``…-{pipelineId[:8]}-trigger`` (DLQ ``…-trigger-dlq``).
    2. ``resource_manifest['sqs_queue_arn']`` — the singular manifest field the
       deploy worker actually writes (``handler.py`` line 1651). The plural dict
       is often empty on the deployed record, so without this fallback every
       manual/run-group start failed with "no trigger queue" even though
       the queue + event-source mapping were provisioned.
    The queue URL is derived from the ARN (``arn:aws:sqs:{region}:{account}:{name}``).
    """
    queue_arns: dict[str, str] = getattr(pipeline, "sqs_queue_arns", None) or {}
    for name, arn in queue_arns.items():
        if name.endswith("trigger") and not name.endswith("trigger-dlq"):
            url = _queue_url_from_arn(arn)
            if url:
                return url

    # Fallback: the singular trigger queue ARN persisted in the resource manifest.
    manifest = getattr(pipeline, "resource_manifest", None) or {}
    if isinstance(manifest, dict):
        arn = manifest.get("sqs_queue_arn") or ""
        if arn and arn.endswith("trigger"):
            return _queue_url_from_arn(arn)
    return None


def _queue_url_from_arn(queue_arn: str) -> str | None:
    """Build the SQS queue URL from its ARN."""
    parts = queue_arn.split(":")
    if len(parts) != 6 or parts[2] != "sqs":
        return None
    _, _, _, region, account_id, name = parts
    return f"https://sqs.{region}.amazonaws.com/{account_id}/{name}"


def build_trigger_event(
    *,
    tenant_id: str,
    pipeline_id: str,
    detail_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the EventBridge-shaped body the trigger worker consumes."""
    detail: dict[str, Any] = {
        "tenant_id": tenant_id,
        "pipeline_id": pipeline_id,
    }
    if detail_extra:
        detail.update(detail_extra)
    return {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": detail,
    }


def _parse_s3_uri(uri: str) -> tuple[str, str] | None:
    """Split an ``s3://bucket/key`` URI into ``(bucket, key)``."""
    if not uri.startswith("s3://"):
        return None
    remainder = uri[len("s3://") :]
    bucket, _, key = remainder.partition("/")
    if not bucket or not key:
        return None
    return bucket, key


def load_original_trigger_envelope(trigger_input_uri: str) -> dict[str, Any] | None:
    """Fetch the ORIGINAL triggering event envelope for a Re-run.

    The trigger worker persists every run's normalized trigger output to
    ``{execution_prefix}trigger/payload.json`` and keeps the untouched incoming
    event under its ``_raw`` key. ``Execution.trigger_input_uri`` points at that
    object, so a Re-run can replay the byte-faithful original event instead of
    reconstructing an approximation.

    Returns ``None`` (never raises) when the pointer is absent/malformed or the
    object cannot be read — the caller then falls back to a minimal event and
    flags the run as an unfaithful replay.
    """
    parsed = _parse_s3_uri(trigger_input_uri or "")
    if not parsed:
        return None
    bucket, key = parsed

    try:
        body = _get_s3_client().get_object(Bucket=bucket, Key=key)["Body"].read()
        payload = json.loads(body)
    except Exception:  # noqa: BLE001 — a missing/expired payload must not break Re-run
        logger.warning(
            "Could not read persisted trigger payload for Re-run",
            extra={"trigger_input_uri": trigger_input_uri},
        )
        return None

    if not isinstance(payload, dict):
        return None
    raw = payload.get("_raw")
    return raw if isinstance(raw, dict) else None


def build_rerun_trigger_event(
    *,
    tenant_id: str,
    pipeline_id: str,
    execution: Any,
    directives: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Build the trigger event for a Re-run of ``execution``.

    Returns ``(event, replay_unresolved)``. Three sources, in order of fidelity:

    1. **The original envelope** (``Execution.trigger_input_uri`` → S3 ``_raw``).
       Replayed verbatim with the Re-run ``directives`` overlaid onto its
       ``detail``, so the trigger worker rebuilds the first node's ``input.json``
       from exactly the fields the original run used. This is the path that makes
       a Re-run reproduce the original.
    2. **An inline persisted payload** (``Execution.trigger_input``), nested under
       ``detail.input`` — the manual-API shape it was captured from.
    3. **Neither** — a minimal directives-only event. The run still starts (the
       trigger worker reconstructs what it can from ``input_subjects``), but it is
       flagged so callers can warn that it may differ from the original.

    Why the overlay in (1) rather than nesting under ``detail.input``: the trigger
    worker reads a manual payload at ``detail.input.detail.*`` but connector /
    EventBridge shapes at ``detail.*``. Nesting an original connector envelope
    under ``detail.input`` would leave every source field unreachable — the run
    would start and then fail source resolution in the first content node.
    """
    input_subjects = getattr(execution, "input_subjects", None)
    asset_extra = {"input_subjects": input_subjects} if input_subjects else {}

    original = load_original_trigger_envelope(getattr(execution, "trigger_input_uri", "") or "")
    if original:
        original_detail = original.get("detail")
        original_detail = original_detail if isinstance(original_detail, dict) else {}
        event = {
            **original,
            "detail": {
                **original_detail,
                "tenant_id": tenant_id,
                "pipeline_id": pipeline_id,
                **asset_extra,
                # Directives last: they must win over anything the original
                # envelope carried (notably ``execution_name``, or this Re-run
                # would collide with the original's name and be deduped away).
                **directives,
            },
        }
        return event, False

    # No replayable original: rebuild a minimal envelope from the SUBJECTS the
    # execution recorded — whole refs, so a run on an asset segment re-runs on that
    # segment with its extent and lane pins, not on the owning asset.
    # Flagged unfaithful so the caller can say so, rather than presenting a
    # reconstruction as a replay.
    subjects = [
        ref
        for ref in (input_subjects or [])
        if isinstance(ref, dict) and (ref.get("assetId") or ref.get("entityId"))
    ]
    event = build_trigger_event(
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        detail_extra={
            **directives,
            "envelope": build_envelope(
                origin=OriginKind.RERUN,
                subjects=subjects,
                params=getattr(execution, "trigger_input", None) or {},
            ),
            **asset_extra,
        },
    )
    return event, True


def enqueue_trigger_event(pipeline: Any, event: dict[str, Any]) -> None:
    """Send one trigger event to the pipeline's trigger queue.

    Raises :class:`TriggerEnqueueError` when the pipeline has no trigger
    queue (a deployed pipeline without trigger infrastructure cannot be
    started — the trigger worker IS the start path).
    """
    queue_url = resolve_trigger_queue_url(pipeline)
    if not queue_url:
        raise TriggerEnqueueError(
            f"Pipeline {getattr(pipeline, 'pipeline_id', '?')} has no trigger queue; "
            "every start flows through the trigger worker"
        )
    _get_sqs_client().send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps(event, default=str),
    )
    logger.info(
        "Enqueued start through trigger worker",
        extra={
            "pipeline_id": event.get("detail", {}).get("pipeline_id", ""),
            "execution_name": event.get("detail", {}).get("execution_name", ""),
            "run_group_id": event.get("detail", {}).get("run_group_id", ""),
        },
    )
