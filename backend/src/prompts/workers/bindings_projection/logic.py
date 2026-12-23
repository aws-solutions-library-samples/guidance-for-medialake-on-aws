"""``PipelinePromptBindingsChanged`` → ``BINDING#`` rows.

Pipeline save writes bindings synchronously through the binding-validate call
; this consumer is the reconciliation path for the same fact announced as
an event, so a save that validated through an older client, or a delete whose
synchronous removal failed, still converges. The event carries the pipeline's
whole set of prompt bindings, so the projection for that pipeline is replaced:
rows the event no longer lists are removed.

Pure logic; the handler owns the repository.
"""

from __future__ import annotations

import json
from typing import Any


def parse_sqs_body(body: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _get(detail: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in detail and detail[key] is not None:
            return detail[key]
    return default


def bindings_from_event(event: dict[str, Any]) -> tuple[str, str, str, list[dict[str, Any]]] | None:
    """``(tenant_id, pipeline_id, pipeline_name, bindings)`` or ``None`` for an unrelated event.

    Each binding is ``{node_id, prompt_ref, range?, label?, version?}``; ``prompt_ref`` is
    the reference exactly as the node stores it (id or slug).
    """
    if event.get("detail-type", event.get("detailType")) != "PipelinePromptBindingsChanged":
        return None
    detail = event.get("detail") or {}
    if not isinstance(detail, dict):
        return None
    tenant_id = _get(detail, "tenant_id", "tenantId")
    pipeline_id = _get(detail, "pipeline_id", "pipelineId")
    if not tenant_id or not pipeline_id:
        return None
    raw = _get(detail, "bindings", default=[]) or []
    bindings: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        node_id = _get(item, "node_id", "nodeId")
        prompt_ref = _get(item, "prompt_ref", "promptRef", "prompt_id", "promptId")
        if not node_id or not prompt_ref:
            continue
        bindings.append(
            {
                "node_id": str(node_id),
                "prompt_ref": str(prompt_ref),
                "range": _get(item, "range"),
                "label": _get(item, "label"),
                "version": _get(item, "version"),
            }
        )
    return (
        str(tenant_id),
        str(pipeline_id),
        str(_get(detail, "pipeline_name", "pipelineName", default="") or ""),
        bindings,
    )
