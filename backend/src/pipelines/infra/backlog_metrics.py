"""Read buffered-event counts from pipeline trigger SQS queues.

A disabled pipeline's trigger event-source mapping is paused, so ingest
events accumulate on its SQS trigger queue. This module reads that depth
(ApproximateNumberOfMessages) so the API can surface a backlog count.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from shared_utilities.config_utils import get_env


def _get_field(pipeline: Any, field: str) -> Any:
    """Read ``field`` from a pipeline object OR a dict (search item / json)."""
    if isinstance(pipeline, dict):
        return pipeline.get(field)
    return getattr(pipeline, field, None)


def _queue_url_from_arn(queue_arn: str) -> str | None:
    """Build the SQS queue URL from its ARN (``arn:aws:sqs:region:acct:name``)."""
    parts = queue_arn.split(":")
    if len(parts) != 6 or parts[2] != "sqs":
        return None
    _, _, _, region, account_id, name = parts
    return f"https://sqs.{region}.amazonaws.com/{account_id}/{name}"


def _trigger_queue_url(pipeline: Any) -> str | None:
    """Resolve the pipeline's trigger queue URL WITHOUT a GetQueueUrl call.

    Prefers the AUTHORITATIVE queue ARN the provisioner recorded on the
    pipeline (the plural ``sqs_queue_arns`` dict, then the singular
    ``resource_manifest['sqs_queue_arn']``), so this is immune to the
    resource-naming scheme. Only when the pipeline carries no recorded ARN
    (legacy rows, or search-index summaries that don't store it) does it fall
    back to reconstructing the name — through the SAME shared builder the
    provisioner uses, with the pipeline's friendly name, so the reconstructed
    name matches the live queue.

    ``RESOURCE_PREFIX`` / ``ENVIRONMENT`` are REQUIRED for the fallback (no
    default): a wrong prefix would build a queue URL that never exists and
    silently report ``None`` backlog for every pipeline.

    Returns ``None`` when no queue can be resolved.
    """
    # 1. Plural dict of provisioned queue ARNs (main queue, not the DLQ).
    queue_arns = _get_field(pipeline, "sqs_queue_arns") or {}
    if isinstance(queue_arns, dict):
        for name, arn in queue_arns.items():
            if name.endswith("trigger") and not name.endswith("trigger-dlq") and arn:
                url = _queue_url_from_arn(arn)
                if url:
                    return url

    # 2. Singular manifest field the deploy worker writes.
    manifest = _get_field(pipeline, "resource_manifest") or {}
    if isinstance(manifest, dict):
        arn = manifest.get("sqs_queue_arn") or ""
        if arn.endswith("trigger"):
            url = _queue_url_from_arn(arn)
            if url:
                return url

    # 3. Fallback for records without a recorded ARN: reconstruct the name via
    #    the shared builder, with the friendly name, so it matches the live queue.
    pipeline_id = _get_field(pipeline, "pipeline_id")
    if not pipeline_id:
        return None
    from shared_utilities.resource_naming import (
        SQS_QUEUE_NAME_MAX_LENGTH,
        build_pipeline_resource_name,
    )

    pipeline_name = _get_field(pipeline, "name") or ""
    prefix = get_env("RESOURCE_PREFIX", required=True)
    env = get_env("ENVIRONMENT", required=True)
    region = os.environ.get("AWS_REGION", "us-east-1")
    account = os.environ.get("ACCOUNT_ID", "")
    name = build_pipeline_resource_name(
        prefix,
        env,
        "pipe",
        pipeline_id,
        pipeline_name,
        "trigger",
        max_length=SQS_QUEUE_NAME_MAX_LENGTH,
    )
    return f"https://sqs.{region}.amazonaws.com/{account}/{name}"


def buffered_event_count(sqs_client, pipeline: Any) -> int | None:
    """Return ApproximateNumberOfMessages on the pipeline's trigger queue, or None.

    Best-effort for AWS errors (NonExistentQueue, access errors, missing
    attributes) — those return None without raising. A missing
    ``RESOURCE_PREFIX`` / ``ENVIRONMENT`` misconfiguration, however, raises
    immediately instead of being swallowed.
    """
    queue_url = _trigger_queue_url(pipeline)
    if not queue_url:
        return None
    try:
        resp = sqs_client.get_queue_attributes(
            QueueUrl=queue_url,
            AttributeNames=["ApproximateNumberOfMessages"],
        )
        return int(resp["Attributes"]["ApproximateNumberOfMessages"])
    except Exception:  # noqa: BLE001 — best-effort metric, must never break the response
        return None


def buffered_event_counts(sqs_client, pipelines: list[Any]) -> dict[str, int | None]:
    """Parallel fan-out for the list endpoint.

    Accepts pipeline objects (or dicts) — the queue is resolved from each
    pipeline's recorded trigger-queue ARN, so backlog reporting is independent
    of the resource-naming scheme. Returns a dict keyed by ``pipeline_id`` with
    the buffered message count (or None on error). Bounded to 10 workers.
    """
    if not pipelines:
        return {}

    def _pid(p: Any) -> str:
        return getattr(p, "pipeline_id", None) or (
            p.get("pipeline_id") if isinstance(p, dict) else ""
        )

    out: dict[str, int | None] = {}
    with ThreadPoolExecutor(max_workers=min(10, len(pipelines))) as ex:
        futures = {ex.submit(buffered_event_count, sqs_client, p): _pid(p) for p in pipelines}
        for fut, pid in futures.items():
            try:
                out[pid] = fut.result()
            except Exception:  # noqa: BLE001 — best-effort, individual future failure is non-fatal
                out[pid] = None
    return out
