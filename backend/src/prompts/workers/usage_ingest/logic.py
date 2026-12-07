"""Usage-ingest normalization — pure-ish logic (no module-level AWS clients).

Normalizes the two inbound event shapes into one execution-record dict:

  * ``PromptExecuted`` (source ``media-lake.pipelines``) — full pipeline context,
    snake_case detail.
  * ``ModelInvoked`` (source ``media-lake.models``, only when it carries a
    ``prompt_id``) — the Models Service invocation event.

The worker writes records idempotently on ``execution_id``; an unparseable or
prompt-less event is skipped (returns ``None``).

"""

from __future__ import annotations

import json
from typing import Any


def _get(detail: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """Return the first present key (supports snake_case + camelCase variants)."""
    for key in keys:
        if key in detail and detail[key] is not None:
            return detail[key]
    return default


def parse_sqs_body(body: str) -> dict[str, Any] | None:
    """Parse an SQS message body into the EventBridge event envelope."""
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def normalize_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize an EventBridge envelope into an execution record, or ``None``."""
    source = event.get("source", "")
    detail = event.get("detail") or {}
    if not isinstance(detail, dict):
        return None

    prompt_id = _get(detail, "prompt_id", "promptId")
    if not prompt_id:
        # ModelInvoked without prompt context, or an unrelated event — skip.
        return None

    tenant_id = _get(detail, "tenant_id", "tenantId")
    if not tenant_id:
        return None

    if source == "media-lake.pipelines":
        record_source = _get(detail, "source", default="pipeline")
        execution_id = _get(detail, "execution_id", "executionId")
    elif source == "media-lake.models":
        record_source = _get(detail, "source", default="ai_model_service")
        execution_id = _get(detail, "execution_id", "executionId", "invocation_id", "invocationId")
    else:
        return None

    if not execution_id:
        return None

    usage = _get(detail, "usage", default={}) or {}
    # The Models Service reports its caller's entity ids in a nested
    # ``callerContext`` (domain/events.ts), not as flat fields. Reading only the
    # flat spellings stored pipeline_execution_id/node_id as None on EVERY
    # models-originated record, so a prompt execution could not be joined back to
    # the pipeline run or the node that ran it — the exact join a reader needs to
    # ask "which prompt produced this metadata value?".
    caller_context = _get(detail, "caller_context", "callerContext", default={}) or {}
    if not isinstance(caller_context, dict):
        caller_context = {}
    prompt_tokens = int(
        _get(usage, "prompt_tokens", "promptTokens", "input_tokens", "inputTokens", default=0) or 0
    )
    completion_tokens = int(
        _get(
            usage,
            "completion_tokens",
            "completionTokens",
            "output_tokens",
            "outputTokens",
            default=0,
        )
        or 0
    )
    total_tokens = int(_get(usage, "total_tokens", "totalTokens", default=0) or 0)
    if not total_tokens:
        # ModelInvoked carries only inputTokens/outputTokens — derive the total.
        total_tokens = prompt_tokens + completion_tokens
    record = {
        "tenant_id": tenant_id,
        "execution_id": execution_id,
        "prompt_id": prompt_id,
        "prompt_version": _get(detail, "prompt_version", "promptVersion"),
        "alias": _get(detail, "alias", "promptAlias"),
        "user_id": _get(detail, "user_id", "userId"),
        "source": record_source,
        "pipeline_execution_id": _get(detail, "pipeline_execution_id", "pipelineExecutionId")
        or _get(caller_context, "execution_id", "executionId"),
        "node_id": _get(detail, "node_id", "nodeId") or _get(caller_context, "node_id", "nodeId"),
        "pipeline_id": _get(detail, "pipeline_id", "pipelineId")
        or _get(caller_context, "pipeline_id", "pipelineId"),
        # ``provider`` / ``providerModelId`` are the Models Service's
        # ModelInvoked field names (domain/events.ts) — without them every
        # models-originated record stored provider/model as None.
        "model_provider": _get(
            detail, "model_provider", "modelProvider", "provider_id", "provider"
        ),
        "model_id": _get(detail, "model_id", "modelId", "providerModelId", "logicalModelId"),
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        },
        "latency_ms": int(_get(detail, "latency_ms", "latencyMs", default=0) or 0),
        "status": _get(detail, "status", default="success"),
        "error_message": _get(detail, "error_message", "errorMessage"),
        "executed_at": _get(detail, "executed_at", "executedAt", "timestamp"),
        # What was actually sent to the model. The Models Service snapshots the
        # rendered IR post-redaction and with presigned query strings stripped;
        # this only carries it through. `user_id` above is the caller, this is the
        # prompt — together they answer "who ran what text".
        "compiled_prompt": _get(detail, "compiled_prompt", "compiledPrompt"),
        "prompt_slot_names": _get(detail, "prompt_slot_names", "promptSlotNames"),
        "redacted_slots": _get(detail, "redacted_slots", "redactedSlots"),
        "enforcement_mode": _get(
            detail,
            "enforcement_mode",
            "enforcementMode",
            "enforcement_applied",
            "enforcementApplied",
        ),
    }
    return record
