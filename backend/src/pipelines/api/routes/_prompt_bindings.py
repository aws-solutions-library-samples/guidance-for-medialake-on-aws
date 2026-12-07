"""Prompt-binding validation wiring for the save/validate routes.

Bridges the pure :mod:`domain.prompt_bindings` rule to the Prompt Service through
:mod:`infra.prompts_gateway`. Fail-closed: an unreachable Prompt Service raises
``CircuitBreakerOpenError`` (503) rather than letting a save through unchecked —
the same stance the Nodes-catalog lookup takes on the same request.

"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aws_lambda_powertools import Logger
from domain.prompt_bindings import (
    BindingVerdict,
    PromptBinding,
    collect_prompt_bindings,
    validate_prompt_bindings,
)
from domain.validation import ValidationResult
from infra.prompts_gateway import PromptsGateway, get_prompts_gateway

logger = Logger(child=True)


def validate_bindings(
    tenant_id: str,
    nodes,
    node_definitions: Mapping[str, Mapping[str, Any]] | None,
    gateway: PromptsGateway | None = None,
) -> ValidationResult:
    """Check every prompt binding in ``nodes`` against the Prompt Service.

    Cheap short-circuit when no node binds a prompt, so a pipeline with no AI
    step never pays a cross-service call for this.
    """
    bindings = collect_prompt_bindings(nodes, node_definitions)
    if not bindings:
        return ValidationResult()
    gw = gateway or get_prompts_gateway()
    verdicts: dict[tuple[str, str | None, tuple[str, ...]], BindingVerdict] = {}

    def _resolve(binding: PromptBinding) -> BindingVerdict:
        # Identical bindings on several nodes (a map fan-out over one prompt) get
        # one call, not one per node.
        key = (binding.prompt_ref, binding.prompt_alias, binding.slot_names)
        if key not in verdicts:
            verdicts[key] = gw.validate_binding(tenant_id, binding)
        return verdicts[key]

    return validate_prompt_bindings(bindings, _resolve)
