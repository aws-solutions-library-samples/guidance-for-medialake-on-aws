"""Invoke-Pipeline node handler (sub-pipelines).

Invokes another managed pipeline as a child execution, carrying parent
lineage (SPAWNED). The node uses the task_token execution pattern
(waitForTaskToken) — it enqueues the child start and parks; the async-job
framework resumes it when the child completes.

The one start path: the child start is
enqueued onto the TARGET pipeline's trigger SQS queue — the same queue
EventBridge and manual triggers use — so the trigger worker is the single
place executions are born. The node NEVER calls ``sfn:StartExecution``.
The queue is resolved by the platform naming convention
``{prefix}-{env}-pipe-{pipelineId[:8]}-trigger`` via ``GetQueueUrl``.

Lineage: the trigger detail carries ``parent_execution_id``,
``parent_node_run_id`` and ``parent_pipeline_id``; the trigger worker
stamps them onto the child execution row (SPAWNED linkage) and into the
child's SFN context. ``is_test`` propagation rides ``test_input_source``
ownership in the trigger worker.

Resume: the node registers a pending job correlated on the
pre-minted child execution name through the ``media-lake.nodes`` source;
the child's terminal event is bridged to a ``NodeExternalJobCompleted``
completion which the router routes back to this parked step — success
delivers the child's declared outputs, failure propagates the child's
error class with drill-through data.

**Collections (1.2.0).** ``collection_mode`` chooses how many children a step starts:

* ``single`` (default) — one child, the step waits for it (1.1.0 behaviour).
* ``start_each`` — one child per item of ``items`` / ``itemsUri``; the step continues
  as soon as they are all enqueued. The compiler gives this mode a plain Lambda Task
  (no task token), and the children are told nobody waits for them
  (``parent_awaits: false``), so their completion is not bridged back.
* ``wait_all`` — one child per item; the step waits until every child finished
  (``register_async_job_group``: one task token, N member jobs). ``failure_policy``
  ``fail_fast`` fails the step on the first failed child; ``wait_for_all`` waits for all
  and succeeds with the failures listed. The output lists every child.

Every child's execution name is derived from (execution, node, map item, redrive, retry,
item index), so a duplicate invocation of the same attempt enqueues the same names and
the trigger worker dedupes them. The step can also be the processor of a
``map-items`` node: each item then gets its own ``single`` child and its own token.

"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from typing import Any

from shared_utilities.resource_naming import build_pipeline_resource_name

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:
    from medialake_node_core.context import NodeContext, NodeInput, NodeOutput
    from node_middleware.decorator import node_handler

from medialake_node_core.async_jobs import (
    GROUP_FAILURE_POLICIES,
    DuplicateAsyncJobError,
    register_async_job_group,
    submit_async_job,
)
from medialake_node_core.errors import NodePermanentError, NodeTransientError
from shared_utilities.trigger_envelope import OriginKind, build_envelope

_sqs_client = None


def _get_sqs_client():
    global _sqs_client  # noqa: PLW0603 — lazy module singleton
    if _sqs_client is None:
        import boto3

        _sqs_client = boto3.client("sqs")
    return _sqs_client


SQS_QUEUE_NAME_MAX_LENGTH = 80


def _resolve_child_trigger_queue_url(
    target_pipeline_id: str, target_pipeline_name: str = ""
) -> str:
    """Resolve the child pipeline's trigger queue URL by building its exact name.

    The provisioner names every pipeline resource
    ``{prefix}-{env}-pipe-{friendly-slug}-{uid}-trigger``
    (``shared_utilities.resource_naming.build_pipeline_resource_name``), where the slug
    comes from the pipeline's DISPLAY NAME and the uid from its id. This node is handed
    an id, so the name has to be supplied with it — and it cannot be discovered instead:
    the node role is capped by a permissions boundary that scopes SQS to ``pipe-*``, and
    ``sqs:ListQueues`` takes no resource condition, so enumeration is denied by design.

    ``targetPipelineName`` is therefore part of addressing a child, exactly as its id is.
    A missing queue means the child is not deployed here — a permanent step failure,
    never a silent skip (authorization is checked at run time).
    """
    # Naming inputs are REQUIRED (no fallback): the deploy worker injects both into every
    # node Lambda. A silently-wrong default would address another deployment.
    resource_prefix = os.environ.get("RESOURCE_PREFIX")
    environment = os.environ.get("ENVIRONMENT")
    if not resource_prefix or not environment:
        raise NodePermanentError(
            "invoke-pipeline: RESOURCE_PREFIX and ENVIRONMENT environment variables are "
            "required to resolve the child trigger queue (no fallback exists). Redeploy "
            "the pipeline so the deploy worker injects them."
        )
    if not target_pipeline_name:
        raise NodePermanentError(
            "invoke-pipeline: 'targetPipelineName' is required alongside "
            "'target_pipeline_id'. A pipeline's trigger queue is named after its display "
            "name, and this node may not enumerate queues to find it (the node role's "
            "permissions boundary scopes SQS to this deployment's pipeline queues, and "
            "sqs:ListQueues cannot be scoped). Set it to the child pipeline's name."
        )

    queue_name = build_pipeline_resource_name(
        resource_prefix,
        environment,
        "pipe",
        target_pipeline_id,
        target_pipeline_name,
        "trigger",
        max_length=SQS_QUEUE_NAME_MAX_LENGTH,
    )

    sqs = _get_sqs_client()
    try:
        resp = sqs.get_queue_url(QueueName=queue_name)
    except sqs.exceptions.QueueDoesNotExist as exc:
        raise NodePermanentError(
            f"invoke-pipeline: child pipeline {target_pipeline_id} "
            f"({target_pipeline_name!r}) has no trigger queue ({queue_name}) — it is not "
            "deployed in this environment, or its display name differs from "
            "'targetPipelineName'"
        ) from exc
    except Exception as exc:
        msg = f"invoke-pipeline: failed to resolve child trigger queue {queue_name}: {exc}"
        raise NodeTransientError(msg) from exc
    return str(resp["QueueUrl"])


def _map_child_input(input_mapping: dict[str, str], source_data: dict[str, Any]) -> dict[str, Any]:
    """Project parent data paths into the child's trigger input."""
    child_input: dict[str, Any] = {}
    for child_key, parent_path in input_mapping.items():
        parts = str(parent_path).split(".")
        value: Any = source_data
        for part in parts:
            if isinstance(value, dict):
                value = value.get(part)
            elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                # `items.0`: inside map-items an iteration's input is {items: [...]}.
                value = value[int(part)]
            else:
                value = None
                break
        if value is not None:
            child_input[child_key] = value
    return child_input


def _child_subject_ids(child_input: dict[str, Any], ctx: NodeContext) -> list[str]:
    """The subject asset ids for the spawned child run.

    An explicit ``assetId`` / ``assetIds`` in the mapped input wins — that is the
    author deliberately pointing the child at something else (a proxy the parent
    just produced, a companion asset). Otherwise the child inherits the parent's
    subject, which is what makes "run this sub-workflow on the same thing" the
    zero-config default.

    A mapping that yields no asset at all returns empty, and the child's own
    trigger worker refuses the start if the child's entry nodes require a subject.
    That refusal belongs there, not here: this node cannot know the child graph.
    """
    explicit = child_input.get("assetIds") or child_input.get("asset_ids")
    if isinstance(explicit, list) and explicit:
        return [str(a) for a in explicit if a]
    single = child_input.get("assetId") or child_input.get("asset_id")
    if single:
        return [str(single)]
    return list(getattr(ctx, "subject_asset_ids", []) or [])


#: How many children a step starts (see the module doc).
COLLECTION_MODES = ("single", "start_each", "wait_all")
#: Most items one step may fan out to; more belong in a map-items node.
MAX_ITEMS_CAP = 500
DEFAULT_MAX_ITEMS = 100
#: Largest list document read from ``itemsUri``.
MAX_ITEMS_URI_BYTES = 16 * 1024 * 1024
#: SQS SendMessageBatch takes at most ten entries.
_SQS_BATCH = 10


def child_execution_name(ctx: NodeContext, index: int | None = None) -> str:
    """Stable per (execution, node, map item, redrive, retry[, item]): dedupe-safe."""
    basis = ":".join(
        str(getattr(ctx, name, "") or "")
        for name in ("execution_id", "instance_id", "chunk_index", "redrive_epoch", "retry_attempt")
    )
    if index is not None:
        basis = f"{basis}:{index}"
    return "child-" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def group_id(ctx: NodeContext) -> str:
    return child_execution_name(ctx).replace("child-", "grp-", 1)


def collection_items(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]) -> list[Any]:
    """The items to start one child each for: ``itemsUri``, else ``items``."""
    uri = str(config.get("itemsUri") or "").strip()
    if uri:
        if not uri.startswith("s3://"):
            raise NodePermanentError(
                f"invoke-pipeline: itemsUri did not resolve to an s3:// URI (got {uri[:80]!r})"
            )
        try:
            document = ctx.s3.get_run_json(uri, max_bytes=MAX_ITEMS_URI_BYTES)
        except ValueError as exc:
            raise NodePermanentError(f"invoke-pipeline: {exc}") from exc
        items = document.get("items") if isinstance(document, dict) else document
    else:
        items = config.get("items")
        if items in (None, ""):
            items = data.get("items")
    if isinstance(items, str):
        raise NodePermanentError(
            "invoke-pipeline: 'items' did not resolve to a list; check the "
            "{{nodes.<alias>.output.<path>}} reference"
        )
    if not isinstance(items, list):
        raise NodePermanentError("invoke-pipeline: the collection modes need a list of items")
    if not items:
        raise NodePermanentError("invoke-pipeline: the item list is empty; nothing to start")
    try:
        cap = int(config.get("max_items") or DEFAULT_MAX_ITEMS)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError("invoke-pipeline: max_items must be a whole number") from exc
    cap = max(1, min(cap, MAX_ITEMS_CAP))
    if len(items) > cap:
        raise NodePermanentError(
            f"invoke-pipeline: {len(items)} items is more than max_items ({cap}); raise it "
            f"(up to {MAX_ITEMS_CAP}) or use a map-items node for larger lists"
        )
    return items


def _trigger_event(
    ctx: NodeContext,
    *,
    target_pipeline_id: str,
    execution_name: str,
    child_input: dict[str, Any],
    awaits: bool,
) -> dict[str, Any]:
    """The EventBridge-shaped trigger event the child's trigger worker consumes."""
    return {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": {
            "tenant_id": ctx.tenant_id,
            "pipeline_id": target_pipeline_id,
            "execution_name": execution_name,
            "correlation_id": ctx.correlation_id,
            # SPAWNED lineage (AR-P2-9) — written once by the trigger worker.
            "parent_execution_id": ctx.execution_id,
            "parent_node_run_id": ctx.node_run_id,
            "parent_pipeline_id": ctx.pipeline_id,
            # Nobody waits for a start_each child: its completion is not bridged.
            **({} if awaits else {"parent_awaits": False}),
            "initiated_by": "parent",
            # The person who started the parent run ("" for an event run). The child's
            # context.triggered_by is this, so a grandchild keeps it too.
            "parent_run_starter": str(getattr(ctx, "triggered_by", "") or ""),
            "input": child_input,
            "envelope": build_envelope(
                origin=OriginKind.SPAWNED,
                subject_asset_ids=_child_subject_ids(child_input, ctx),
                params=child_input,
                triggered_by=ctx.node_run_id,
            ),
        },
    }


def _send_all(queue_url: str, events: list[dict[str, Any]]) -> None:
    """Enqueue every child start; a batch entry that fails is retried by the step."""
    sqs = _get_sqs_client()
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
            # Retried: the names are stable, so children already started dedupe.
            raise NodeTransientError(
                f"invoke-pipeline: {len(failed)} child start(s) could not be enqueued"
            )


def _item_input(input_mapping: dict[str, str], item: Any, data: dict[str, Any], key: str):
    """A child's input: the step's mapping over its input, plus the item under ``key``."""
    child_input = _map_child_input(input_mapping, data)
    child_input[key] = item
    if isinstance(item, dict):
        # An item that names its asset makes that asset the child's subject.
        for name in ("assetId", "asset_id", "assetIds", "asset_ids"):
            if name in item and name not in child_input:
                child_input[name] = item[name]
    return child_input


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Start one child pipeline (or one per item) through its trigger queue.

    Config fields:
        target_pipeline_id / targetPipelineName: The pipeline to invoke.
        target_environment: Which alias/environment to run (default: production).
        input_mapping: Dict mapping child input fields to parent data paths.
        propagate_abort: Whether to cascade parent abort to child (default: true).
        timeout_seconds: Max wait for child completion (default 900s).
        collection_mode: single | start_each | wait_all (default single).
        items / itemsUri / item_input_key / max_items / failure_policy: collections.
    """
    config = ctx.config
    target_pipeline_id = config.get("target_pipeline_id")
    if not target_pipeline_id:
        msg = "invoke-pipeline: 'target_pipeline_id' config field is required"
        raise NodePermanentError(msg)
    target_pipeline_id = str(target_pipeline_id)
    mode = str(config.get("collection_mode") or "single")
    if mode not in COLLECTION_MODES:
        raise NodePermanentError(
            f"invoke-pipeline: collection_mode must be one of {', '.join(COLLECTION_MODES)}"
        )
    if mode != "single" and getattr(ctx, "chunk_index", None) is not None:
        raise NodePermanentError(
            "invoke-pipeline: inside map-items each item already gets its own step; use "
            "collection_mode 'single' there"
        )

    target_environment = config.get("target_environment", "production")
    input_mapping = config.get("input_mapping", {}) or {}
    propagate_abort = bool(config.get("propagate_abort", True))
    try:
        timeout_seconds = int(config.get("timeout_seconds") or 900)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError("invoke-pipeline: timeout_seconds must be a whole number") from exc
    if not 60 <= timeout_seconds <= 604800:
        raise NodePermanentError("invoke-pipeline: timeout_seconds must be 60 to 604800")
    data = inputs.data or {}

    queue_url = _resolve_child_trigger_queue_url(
        target_pipeline_id, str(config.get("targetPipelineName") or "")
    )
    common = {
        "child_pipeline_id": target_pipeline_id,
        "target_environment": target_environment,
        "parent_execution_id": ctx.execution_id,
        "parent_node_run_id": ctx.node_run_id,
        "parent_pipeline_id": ctx.pipeline_id,
        "propagate_abort": propagate_abort,
    }

    if mode == "single":
        return _start_single(
            ctx,
            queue_url=queue_url,
            target_pipeline_id=target_pipeline_id,
            child_input=_map_child_input(input_mapping, data),
            timeout_seconds=timeout_seconds,
            common=common,
        )

    items = collection_items(ctx, config, data)
    key = str(config.get("item_input_key") or "item").strip() or "item"
    children = [
        {
            "index": i,
            "child_execution_id": child_execution_name(ctx, i),
            "input": _item_input(input_mapping, item, data, key),
        }
        for i, item in enumerate(items)
    ]
    events = [
        _trigger_event(
            ctx,
            target_pipeline_id=target_pipeline_id,
            execution_name=c["child_execution_id"],
            child_input=c["input"],
            awaits=mode == "wait_all",
        )
        for c in children
    ]

    if mode == "wait_all":
        policy = str(config.get("failure_policy") or "fail_fast")
        if policy not in GROUP_FAILURE_POLICIES:
            raise NodePermanentError(
                f"invoke-pipeline: failure_policy must be one of {', '.join(GROUP_FAILURE_POLICIES)}"
            )
        gid = group_id(ctx)
        # Every member is registered BEFORE any child is started, so no child can
        # finish before the record that resumes this step exists.
        register_async_job_group(
            ctx, group_id=gid, size=len(children), failure_policy=policy, timeout_s=timeout_seconds
        )
        for c in children:
            with contextlib.suppress(DuplicateAsyncJobError):
                # A duplicate invocation of this attempt registered it already.
                submit_async_job(
                    ctx,
                    job_type="media-lake.nodes",
                    external_ref=c["child_execution_id"],
                    timeout_s=timeout_seconds,
                    metadata={
                        "node": "invoke-pipeline",
                        "group_id": gid,
                        "group_index": c["index"],
                        "child_execution_id": c["child_execution_id"],
                        **common,
                    },
                )

    ctx.logger.info(
        "invoke-pipeline: enqueueing children through the trigger worker",
        extra={"target_pipeline_id": target_pipeline_id, "mode": mode, "count": len(children)},
    )
    _send_all(queue_url, events)
    return NodeOutput(
        data={
            **common,
            "collection_mode": mode,
            "count": len(children),
            "children": [
                {"index": c["index"], "child_execution_id": c["child_execution_id"]}
                for c in children
            ],
            "status": "started" if mode == "start_each" else "submitted",
        },
    )


def _start_single(
    ctx: NodeContext,
    *,
    queue_url: str,
    target_pipeline_id: str,
    child_input: dict[str, Any],
    timeout_seconds: int,
    common: dict[str, Any],
) -> NodeOutput:
    """One child, and the step waits for it (the 1.1.0 path, with a stable name)."""
    name = child_execution_name(ctx)
    # Registered before the start, so a fast child can never finish first.
    try:
        submit_async_job(
            ctx,
            job_type="media-lake.nodes",
            external_ref=name,
            timeout_s=timeout_seconds,
            metadata={"node": "invoke-pipeline", "child_execution_id": name, **common},
        )
    except DuplicateAsyncJobError:
        ctx.logger.info(
            "invoke-pipeline: pending job already registered (idempotent retry)",
            extra={"child_execution_name": name},
        )
    ctx.logger.info(
        "invoke-pipeline: enqueueing child start through the trigger worker",
        extra={"target_pipeline_id": target_pipeline_id, "child_execution_name": name},
    )
    event = _trigger_event(
        ctx,
        target_pipeline_id=target_pipeline_id,
        execution_name=name,
        child_input=child_input,
        awaits=True,
    )
    _get_sqs_client().send_message(QueueUrl=queue_url, MessageBody=json.dumps(event, default=str))
    return NodeOutput(
        data={
            **common,
            "collection_mode": "single",
            "child_execution_id": name,
            "child_execution_name": name,
            "child_input": child_input,
            "status": "submitted",
        },
    )
