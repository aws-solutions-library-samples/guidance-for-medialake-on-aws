"""Prompt-binding validation and recording for the save, validate and delete routes.

Bridges the pure :mod:`domain.prompt_bindings` rule to the Prompt Service through
:mod:`infra.prompts_gateway`. Fail-closed: an unreachable Prompt Service raises
``CircuitBreakerOpenError`` (503) rather than letting a save through unchecked —
the same stance the Nodes-catalog lookup takes on the same request.

Two steps on a save: ``validate_bindings`` before the write,
then ``record_bindings`` once the pipeline id exists — it re-calls the validate
route with the binding context so the Prompt Service writes its ``BINDING#`` rows,
and publishes ``PipelinePromptBindingsChanged`` for other consumers. A delete calls
``remove_bindings``. Every call carries the saving user.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aws_lambda_powertools import Logger
from domain.events import PipelinePromptBindingsChanged
from domain.prompt_bindings import (
    BindingVerdict,
    PromptBinding,
    collect_prompt_bindings,
    validate_prompt_bindings,
)
from domain.validation import ValidationResult
from infra.prompts_gateway import Actor, BindingContext, PromptsGateway, get_prompts_gateway

from shared_utilities.events import publish_event

logger = Logger(child=True)


def _actor(ctx: Any) -> Actor | None:
    if ctx is None:
        return None
    user_id = str(getattr(ctx, "user_id", "") or "")
    raw = getattr(ctx, "permissions", None) or ()
    permissions = tuple(str(p) for p in (raw.split(",") if isinstance(raw, str) else raw) if p)
    return Actor(user_id=user_id, permissions=permissions) if user_id else None


def validate_bindings(
    tenant_id: str,
    nodes,
    node_definitions: Mapping[str, Mapping[str, Any]] | None,
    gateway: PromptsGateway | None = None,
    *,
    ctx: Any = None,
) -> ValidationResult:
    """Check every prompt binding in ``nodes`` against the Prompt Service.

    Cheap short-circuit when no node binds a prompt, so a pipeline with no AI
    step never pays a cross-service call for this.
    """
    bindings = collect_prompt_bindings(nodes, node_definitions)
    if not bindings:
        return ValidationResult()
    gw = gateway or get_prompts_gateway()
    actor = _actor(ctx)
    verdicts: dict[tuple, BindingVerdict] = {}

    def _resolve(binding: PromptBinding) -> BindingVerdict:
        # Identical bindings on several nodes (a map fan-out over one prompt) get
        # one call, not one per node.
        key = (
            binding.prompt_ref,
            binding.range,
            binding.label,
            binding.version,
            binding.variable_names,
            repr(binding.model),
            repr(binding.inline),
        )
        if key not in verdicts:
            verdicts[key] = gw.validate_binding(tenant_id, binding, actor=actor)
        return verdicts[key]

    return validate_prompt_bindings(bindings, _resolve)


def record_bindings(
    tenant_id: str,
    pipeline_id: str,
    pipeline_name: str,
    nodes,
    node_definitions: Mapping[str, Mapping[str, Any]] | None,
    gateway: PromptsGateway | None = None,
    *,
    ctx: Any = None,
    user_id: str = "",
) -> None:
    """Write the pipeline's binding rows and announce them.

    Runs AFTER the pipeline is stored, so the save never fails on bookkeeping:
    a refused or failed row write is logged and the bindings-projection worker
    reconciles it from the event.
    """
    bindings = collect_prompt_bindings(nodes, node_definitions)
    gw = gateway or get_prompts_gateway()
    actor = _actor(ctx)
    context = BindingContext(pipeline_id=pipeline_id, pipeline_name=pipeline_name)
    for binding in bindings:
        if binding.inline is not None:
            continue
        try:
            gw.validate_binding(tenant_id, binding, actor=actor, context=context)
        except Exception as exc:  # the event below reconciles
            logger.warning(
                "Prompt binding row not written",
                extra={"prompt_ref": binding.prompt_ref, "error": str(exc)},
            )
    try:
        publish_event(
            PipelinePromptBindingsChanged(
                pipeline_id=pipeline_id,
                tenant_id=tenant_id,
                pipeline_name=pipeline_name,
                bindings=[
                    {
                        "node_id": b.instance_id,
                        "prompt_ref": b.prompt_ref,
                        "range": b.range,
                        "label": b.label,
                        "version": b.version,
                    }
                    for b in bindings
                    if b.inline is None
                ],
                performed_by=user_id,
            )
        )
    except Exception as exc:
        logger.warning("PipelinePromptBindingsChanged not published", extra={"error": str(exc)})


def remove_bindings(
    tenant_id: str,
    pipeline_id: str,
    nodes,
    node_definitions: Mapping[str, Mapping[str, Any]] | None,
    gateway: PromptsGateway | None = None,
    *,
    user_id: str = "",
) -> None:
    """A pipeline delete was accepted: drop its rows and announce an empty set."""
    bindings = collect_prompt_bindings(nodes, node_definitions)
    gw = gateway or get_prompts_gateway()
    for ref in sorted({b.prompt_ref for b in bindings if b.inline is None and b.prompt_ref}):
        gw.remove_bindings(tenant_id, ref, pipeline_id)
    if not bindings:
        return
    try:
        publish_event(
            PipelinePromptBindingsChanged(
                pipeline_id=pipeline_id,
                tenant_id=tenant_id,
                bindings=[],
                performed_by=user_id,
            )
        )
    except Exception as exc:
        logger.warning("PipelinePromptBindingsChanged not published", extra={"error": str(exc)})
