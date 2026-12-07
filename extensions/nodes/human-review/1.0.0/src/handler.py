"""Main handler for the human-review pipeline node (execution pattern
``HUMAN_APPROVAL``).

This node is the workflow entry point into the Review Service. At
execution it creates a review via ``POST /v1/reviews`` using the node-middleware
SigV4 HTTP client. All review business logic stays behind the API in the reviews
domain; this node **never imports reviews code** and speaks only the HTTP contract,
through ``medialake_node_core.reviews``.

Every review lives in a queue. The node names one (``queueId``; empty means the review
type's default queue, then General) and may name assignees; with nobody named the review
waits in its queue until a member claims it. A team takes queue work by being a member of
the queue. The request and its error mapping come from the shared node core, so a 429 or
5xx is retried and an unknown queue or type is a permanent failure.

Contract:

* The review is created carrying ``workflowExecutionId`` (the SFN execution),
  ``pipelineId``, and ``stepToken`` (the ``.waitForTaskToken`` task token) so the
  Review Service can resume the paused workflow on decision or timeout.
* **Tenant binding is header-only**: the SigV4 client sends the tenant as the
  signature-covered ``X-Tenant-Id`` header. The node never puts tenant identity in the
  body.
* **Retry idempotency:** a ``409 DUPLICATE_REVIEW`` whose stored token matches the one
  this node sent is the same task re-driven and resumes that review; a different token
  is a genuine duplicate and fails permanently.

``waitForCompletion=false`` creates the review and returns immediately: the SFN
generator emits a plain Task for that shape, so the workflow continues and downstream
steps may subscribe to ``ReviewDecisionSubmitted``.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available (local test runs).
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
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.errors import NodeContractError  # noqa: E402
from medialake_node_core.reviews import create_review, review_request  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event name (observability parity with the other nodes).
JOURNAL_REVIEW_CREATED = "HUMAN_REVIEW_REVIEW_CREATED"


def _resolve_assets(config: dict[str, Any], inputs: NodeInput) -> list[dict[str, Any]]:
    """Resolve the review's asset list (config → upstream data fallback).

    Config ``assets`` (a list of ``{assetId, role?, type?, segments?}`` dicts)
    wins. Otherwise a single primary asset is derived from
    ``inputs.data.detail.asset_id`` then ``inputs.data.asset_id``.
    """
    cfg_assets = config.get("assets")
    if isinstance(cfg_assets, list) and cfg_assets:
        return [a for a in cfg_assets if isinstance(a, dict)]

    data = inputs.data or {}
    detail = data.get("detail") or {}
    asset_id = detail.get("asset_id") or data.get("asset_id")
    if asset_id:
        return [{"assetId": asset_id, "role": "primary"}]
    return []


def _build_request_body(
    ctx: NodeContext,
    config: dict[str, Any],
    assets: list[dict[str, Any]],
    task_token: str,
) -> dict[str, Any]:
    """Assemble the ``POST /reviews`` body (camelCase, tenant-free, empty values omitted)."""
    # An explicit due date wins; otherwise derive one from timeoutHours so the
    # Review Service schedules the primary timeout. SLA defaulting when
    # neither is supplied is the review type's responsibility.
    due_at = config.get("dueAt")
    if not due_at:
        timeout_hours = config.get("timeoutHours")
        if timeout_hours is not None and ctx.time is not None:
            from datetime import timedelta

            fires_at = ctx.time.now_utc() + timedelta(hours=float(timeout_hours))
            due_at = fires_at.strftime("%Y-%m-%dT%H:%M:%SZ")

    return review_request(
        type_id=config["reviewType"],
        title=config.get("title") or f"Review: {ctx.pipeline_id}",
        assets=assets,
        queue_id=config.get("queueId"),
        assignees=config.get("assignees"),
        # The task token is the workflow's resume handle, persisted as the review's
        # stepToken (never echoed back). Only for the .waitForTaskToken shape.
        step_token=task_token or None,
        workflow_execution_id=ctx.execution_id,
        pipeline_id=ctx.pipeline_id,
        priority=config.get("priority"),
        instructions=config.get("instructions"),
        timeoutAction=config.get("timeoutAction"),
        dueAt=due_at,
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Create a Review Service review for a Human Review pipeline gate.

    Flow:
        1. Resolve config (``reviewType`` required) + the asset list.
        2. Read the SFN task token (``ctx.task_token``, injected by the
           ``.waitForTaskToken`` integration). ``waitForCompletion=true``
           without a token is a hard configuration error.
        3. ``POST /v1/reviews`` via the SigV4 middleware client: the body names the
           queue (optional) and assignees (optional) and carries
           ``workflowExecutionId``, ``pipelineId``, ``stepToken``; tenant rides
           the signed header only.
        4. ``201`` → surface ``{reviewId}``. ``409 DUPLICATE_REVIEW`` with a
           matching stored token → the same review (a re-drive). Anything else
           raises the node error contract class for it.

    Returns:
        NodeOutput whose ``data`` carries ``{review_id, workflow_execution_id,
        wait_for_completion}``.

    Raises:
        ValueError: ``reviewType`` missing, no reviewable asset, or a
            waitForCompletion gate with no task token.
        RuntimeError: no Reviews API origin is configured.
        NodeThrottledError, NodeTransientError: 429 or 5xx (retried).
        NodePermanentError: an unknown queue or review type, a refused request, or
            a genuine duplicate.
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config or {}

    review_type = config.get("reviewType")
    if not review_type:
        raise ValueError(
            "human-review: 'reviewType' is required in node config (the Review "
            "Service review type id)."
        )

    wait_for_completion = config.get("waitForCompletion", True)

    assets = _resolve_assets(config, inputs)
    if not assets:
        raise ValueError(
            "human-review: no asset to review — provide 'assets' in config or "
            "ensure inputs.data.detail.asset_id / inputs.data.asset_id is present."
        )

    task_token = getattr(ctx, "task_token", "") or ""
    if wait_for_completion and not task_token:
        raise ValueError(
            "human-review: waitForCompletion is true but no SFN task token was "
            "injected — the .waitForTaskToken integration must supply one so the "
            "Review Service can resume the workflow."
        )

    body = _build_request_body(ctx, config, assets, task_token)

    log.info(
        "human-review: creating review",
        extra={
            "review_type": review_type,
            "queue_id": body.get("queueId"),
            "wait_for_completion": wait_for_completion,
            "asset_count": len(assets),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    created = create_review(ctx.http, body)
    review_id = created.review_id
    if created.outcome == "already_open":
        # No task token was sent (waitForCompletion off) and this execution already
        # opened its review: nothing waits on it, so report that one.
        review_id = (created.existing_ids or [None])[0]
    if created.outcome == "resumed":
        log.info(
            "human-review: duplicate review with matching token, an idempotent re-drive",
            extra={"review_id": review_id, "execution_id": ctx.execution_id},
        )
    if not review_id:
        raise NodeContractError("human-review: the Reviews API did not identify the review")

    log.info(
        JOURNAL_REVIEW_CREATED,
        extra={
            "journal_event": JOURNAL_REVIEW_CREATED,
            "review_id": review_id,
            "review_type": review_type,
            "wait_for_completion": wait_for_completion,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "review_id": review_id,
            "workflow_execution_id": ctx.execution_id,
            "wait_for_completion": wait_for_completion,
        }
    )
