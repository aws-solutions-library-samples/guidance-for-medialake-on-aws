"""Requeue Self node handler (1.0.0).

Re-starts the pipeline it runs in, once per item, as ``spawned`` starts on its own
trigger queue (pipeline). Built for the live-hour pipeline's hourly
finalize sweep: a scheduled run lists the hours whose last window never closed them
(``{{nodes.classify.output.stale}}``) and this step starts one run per hour, so each
hour is finalized by a normal run of the same pipeline with its own state group.

**Addressing.** It never takes a pipeline id or name: it starts ``ctx.pipeline_id``
through ``PIPELINE_TRIGGER_QUEUE_NAME``, which the deploy worker injects into
``requeue-self`` nodes only, computed with the provisioner's own queue-name rule, so
it always names the queue the deploy created. ``GetQueueUrl`` and
``SendMessageBatch`` are already allowed for ``{prefix}-{env}-pipe-*`` on the
pipeline role.

**Loop bound.** The step refuses (``NodePermanentError``) unless ``runOrigin`` (the
run's ``origin.kind``, bound to a trigger node's output) equals ``requireOrigin``
(``schedule``). The starts it makes are ``spawned``, so a re-queued run can never
re-queue again: the self-recursion depth is exactly one. Validation (``PIPE_041``)
refuses a pipeline without a schedule trigger, another ``requireOrigin`` or a literal
``runOrigin``.

**Message.** The ``PipelineTriggerRequested`` shape ``invoke-pipeline`` sends:
``pipeline_id = ctx.pipeline_id``, ``parent_awaits: false`` (nobody waits for these
runs), SPAWNED lineage, and an envelope with the item's ``assetId`` as the only
subject. Each start's execution name is derived from (execution, instance, map item,
redrive, retry attempt, item index). A step retry after a partial batch failure
therefore re-sends under new names; the duplicates are harmless because single
flight holds a duplicate until the first run for that group ends, and its own
``classify`` then skips a finished hour.

**Edge cases.** An empty list returns ``{started: 0}`` without sending. More than
``max_items`` items is ``NodePermanentError``. A failed batch entry is
``NodeTransientError`` (the step retries). A missing queue is ``NodePermanentError``:
the pipeline is not deployed as the environment says.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)
from shared_utilities.trigger_envelope import OriginKind, build_envelope  # noqa: E402

__all__ = ["QUEUE_ENV", "execution_name", "handler", "trigger_event"]

#: Injected by the deploy worker into requeue-self nodes only.
QUEUE_ENV = "PIPELINE_TRIGGER_QUEUE_NAME"
MAX_ITEMS_CAP = 500
DEFAULT_REQUIRE_ORIGIN = "schedule"
#: SQS SendMessageBatch takes at most ten entries.
_SQS_BATCH = 10

_sqs_client: Any = None


def _sqs() -> Any:
    global _sqs_client  # noqa: PLW0603 — lazy module singleton
    if _sqs_client is None:
        import boto3  # noqa: PLC0415

        _sqs_client = boto3.client("sqs")
    return _sqs_client


def execution_name(ctx: NodeContext, index: int) -> str:
    """Stable per (execution, instance, map item, redrive, retry, item index)."""
    basis = ":".join(
        str(getattr(ctx, name, "") or "")
        for name in ("execution_id", "instance_id", "chunk_index", "redrive_epoch", "retry_attempt")
    )
    digest = hashlib.sha256(f"{basis}:{index}".encode()).hexdigest()[:32]
    return f"requeue-{digest}"


def _asset_id(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        return str(item.get("assetId") or item.get("asset_id") or "").strip()
    return ""


def trigger_event(ctx: NodeContext, item: Any, index: int) -> dict[str, Any]:
    """The ``PipelineTriggerRequested`` event that re-starts this pipeline for ``item``."""
    asset_id = _asset_id(item)
    params = dict(item) if isinstance(item, dict) else {"assetId": asset_id}
    return {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": {
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_name": execution_name(ctx, index),
            "correlation_id": ctx.correlation_id,
            "parent_execution_id": ctx.execution_id,
            "parent_node_run_id": ctx.node_run_id,
            "parent_pipeline_id": ctx.pipeline_id,
            "parent_awaits": False,
            "initiated_by": "parent",
            # The person who started the parent run ("" for an event run). The child's
            # context.triggered_by is this, so a grandchild keeps it too.
            "parent_run_starter": str(getattr(ctx, "triggered_by", "") or ""),
            "input": params,
            "envelope": build_envelope(
                origin=OriginKind.SPAWNED,
                subject_asset_ids=[asset_id],
                params=params,
                triggered_by=ctx.node_run_id,
            ),
        },
    }


def _items(config: dict[str, Any]) -> list[Any]:
    items = config.get("items")
    if items in (None, ""):
        return []
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError as exc:
            raise NodePermanentError(
                "requeue-self: 'items' did not resolve to a list; check the "
                "{{nodes.<alias>.output.<path>}} reference"
            ) from exc
    if not isinstance(items, list):
        raise NodePermanentError("requeue-self: 'items' must be a list")
    return items


def _max_items(config: dict[str, Any]) -> int:
    try:
        cap = int(config.get("max_items") or MAX_ITEMS_CAP)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError("requeue-self: max_items must be a whole number") from exc
    return max(1, min(cap, MAX_ITEMS_CAP))


def _queue_url() -> str:
    name = os.environ.get(QUEUE_ENV, "").strip()
    if not name:
        raise NodePermanentError(
            f"requeue-self: {QUEUE_ENV} is not set. The deploy worker injects it into "
            "requeue-self nodes; redeploy the pipeline."
        )
    sqs = _sqs()
    try:
        return str(sqs.get_queue_url(QueueName=name)["QueueUrl"])
    except sqs.exceptions.QueueDoesNotExist as exc:
        raise NodePermanentError(
            f"requeue-self: this pipeline's trigger queue {name} does not exist; the "
            "pipeline is not deployed as its environment says"
        ) from exc
    except Exception as exc:  # noqa: BLE001 — anything else is worth a retry
        raise NodeTransientError(
            f"requeue-self: failed to resolve trigger queue {name}: {exc}"
        ) from exc


def _send(queue_url: str, events: list[dict[str, Any]]) -> None:
    sqs = _sqs()
    for start in range(0, len(events), _SQS_BATCH):
        chunk = events[start : start + _SQS_BATCH]
        response = sqs.send_message_batch(
            QueueUrl=queue_url,
            Entries=[
                {"Id": str(start + i), "MessageBody": json.dumps(e, default=str)}
                for i, e in enumerate(chunk)
            ],
        )
        failed = response.get("Failed") or []
        if failed:
            raise NodeTransientError(
                f"requeue-self: {len(failed)} of {len(chunk)} starts were not enqueued "
                f"({failed[0].get('Code', '')}); the step retries"
            )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    """Re-start this pipeline once per item, only from a ``requireOrigin`` run."""
    config = ctx.config or {}
    require = str(config.get("requireOrigin") or DEFAULT_REQUIRE_ORIGIN)
    run_origin = str(config.get("runOrigin") or "")
    if run_origin != require:
        raise NodePermanentError(
            f"requeue-self: this run's origin is {run_origin or 'unknown'!r}, and the step "
            f"re-queues only from {require!r} runs. A re-queued run is 'spawned', so it can "
            "never re-queue again."
        )
    items = _items(config)
    if not items:
        return NodeOutput(data={"started": 0, "execution_names": []})
    cap = _max_items(config)
    if len(items) > cap:
        raise NodePermanentError(
            f"requeue-self: {len(items)} items is more than max_items ({cap}, at most "
            f"{MAX_ITEMS_CAP})"
        )
    missing = [i for i, item in enumerate(items) if not _asset_id(item)]
    if missing:
        raise NodePermanentError(
            f"requeue-self: items {missing[:5]} carry no assetId; each item names the "
            "subject its run is for"
        )
    events = [trigger_event(ctx, item, index) for index, item in enumerate(items)]
    _send(_queue_url(), events)
    names = [e["detail"]["execution_name"] for e in events]
    ctx.logger.info("requeue-self: re-queued", extra={"started": len(names)})
    return NodeOutput(data={"started": len(names), "execution_names": names})
