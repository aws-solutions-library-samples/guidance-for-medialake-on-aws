"""Prompt bindings — the contract between a node's ``slots`` map and its prompt.

A node that runs a prompt stores ``{"prompt": {"promptId": <ref>, "alias": ...},
"slots": {name: "{{path}}"}}``. Nothing about that binding is checked by the node
manifest: ``slots`` is an open object, and the prompt's declared slots live in
another service. So a slot renamed on either side, or a required slot never
mapped, was not an error anywhere — it degraded at execution to an empty render
and a model answering a question with a hole in it.

This module is the pure half of closing that gap. It collects every binding a
pipeline declares (including the slots a node fills *itself*, which the manifest
announces by declaring an ``imageSlot`` config property, or by listing them as
``filledSlots`` on its ``prompt`` parameter's value schema) and turns the Prompt
Service's verdict into pipeline validation errors:

* ``PIPE_018`` — the prompt the node names does not exist in this tenant (or is
  archived). A pipeline template imported without the prompt it binds by slug
  fails here, at save, with the prompt named — not at its first execution.
* ``PIPE_019`` — the node maps a slot the prompt does not declare.
* ``PIPE_020`` — the prompt requires a slot the node never maps.

The verdict itself comes from ``POST /prompts/{ref}/bindings/validate`` through
``infra.prompts_gateway``; this module never does I/O, so the rule is testable
without a service.

"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from domain.models import NodeConfig
from domain.validation import ValidationResult

__all__ = [
    "PROMPT_NOT_FOUND",
    "PROMPT_SLOT_MISSING",
    "PROMPT_SLOT_UNKNOWN",
    "BindingVerdict",
    "PromptBinding",
    "PromptBindingResolver",
    "collect_prompt_bindings",
    "validate_prompt_bindings",
]

PROMPT_NOT_FOUND = "PIPE_018"
PROMPT_SLOT_UNKNOWN = "PIPE_019"
PROMPT_SLOT_MISSING = "PIPE_020"

#: The slot a node writes itself when its manifest declares an ``imageSlot``
#: config property and the author leaves it unset. Mirrors the node handlers'
#: own default (``analyze-image``, ``read-lower-thirds``).
_DEFAULT_IMAGE_SLOT = "image_url"


@dataclass(frozen=True)
class PromptBinding:
    """One node's binding to one prompt, as the pipeline declares it."""

    instance_id: str
    node_alias: str
    node_type: str
    prompt_ref: str
    prompt_alias: str | None
    #: Slot names the node supplies — the ``slots`` map keys plus any slot the node
    #: fills itself (an ``imageSlot``).
    slot_names: tuple[str, ...]


@dataclass(frozen=True)
class BindingVerdict:
    """What the Prompt Service said about one binding."""

    found: bool
    unknown_slots: tuple[str, ...] = ()
    missing_required_slots: tuple[str, ...] = ()
    #: Free text for the not-found case (the service's own message), so the error
    #: says WHY rather than just that.
    detail: str = ""
    resolved_against: str = "version"
    declared_slots: tuple[str, ...] = field(default_factory=tuple)


#: Answers "given this binding, what does the prompt say?" — the injected I/O.
PromptBindingResolver = Callable[[PromptBinding], BindingVerdict]


def _node_injected_slots(node: NodeConfig, definition: Mapping[str, Any] | None) -> set[str]:
    """Slots the node fills at execution without the author mapping them.

    Read from the catalog definition, not from a list of node types: a node that
    declares an ``imageSlot`` config property is announcing that it writes the
    resolved image URL into the slot that property names (default ``image_url``).
    The author may leave the property unset, so the default is honoured here too.
    """
    schema = (definition or {}).get("config_schema") or (definition or {}).get("configSchema") or {}
    properties = schema.get("properties") if isinstance(schema, dict) else None
    # The catalog client snake-cases the WHOLE payload recursively
    # (``to_snake_case_dict``), so the JSON-Schema property ``imageSlot`` arrives as
    # ``image_slot``; a locally-loaded manifest keeps ``imageSlot``. Accept both —
    # found live on a test deployment, where every hydrated analyze-image pipeline was refused
    # PIPE_020 for the very slot the node fills itself.
    if not isinstance(properties, dict):
        return set()
    injected = _prompt_filled_slots(properties)
    if not ({"imageSlot", "image_slot"} & set(properties)):
        return injected
    configured = (node.configuration or {}).get("imageSlot")
    if isinstance(configured, str) and configured.strip():
        return injected | {configured.strip()}
    return injected | {_DEFAULT_IMAGE_SLOT}


def _prompt_filled_slots(properties: Mapping[str, Any]) -> set[str]:
    """Slots a node builds itself, listed as ``filledSlots`` on its ``prompt`` property.

    For a node that renders the whole slot map from its own input (``validate-hour``
    builds the transcript cues from the hour's lane), so there is no ``slots`` map
    for the author to fill. ``filled_slots`` is the same key after the catalog
    client's snake-casing.
    """
    prompt = properties.get("prompt")
    if not isinstance(prompt, Mapping):
        return set()
    names = prompt.get("filledSlots") or prompt.get("filled_slots") or []
    if not isinstance(names, list):
        return set()
    return {str(n).strip() for n in names if isinstance(n, str) and n.strip()}


def collect_prompt_bindings(
    nodes: list[NodeConfig],
    node_definitions: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[PromptBinding]:
    """Every prompt binding in ``nodes``, in node order.

    A ``prompt`` block naming no reference is not a binding (the manifest's own
    schema refuses it); a ``slots`` value that is not a map contributes no names.
    """
    definitions = node_definitions or {}
    bindings: list[PromptBinding] = []
    for node in nodes:
        config = node.configuration or {}
        prompt = config.get("prompt")
        if not isinstance(prompt, dict):
            continue
        ref = prompt.get("promptId") or prompt.get("prompt_id") or prompt.get("slug")
        if not isinstance(ref, str) or not ref.strip():
            continue
        alias = prompt.get("alias")
        slots = config.get("slots")
        names = set(slots.keys()) if isinstance(slots, dict) else set()
        names |= _node_injected_slots(node, definitions.get(node.node_type))
        bindings.append(
            PromptBinding(
                instance_id=node.instance_id,
                node_alias=node.alias,
                node_type=node.node_type,
                prompt_ref=ref.strip(),
                prompt_alias=str(alias) if isinstance(alias, str) and alias else None,
                slot_names=tuple(sorted(names)),
            )
        )
    return bindings


def validate_prompt_bindings(
    bindings: list[PromptBinding], resolve: PromptBindingResolver
) -> ValidationResult:
    """Turn each binding's verdict into pipeline validation errors."""
    result = ValidationResult()
    for binding in bindings:
        where = f"node '{binding.node_alias}' ({binding.instance_id})"
        verdict = resolve(binding)
        if not verdict.found:
            result.add(
                PROMPT_NOT_FOUND,
                f"{where} binds prompt '{binding.prompt_ref}', which does not exist in this "
                f"tenant{': ' + verdict.detail if verdict.detail else ''}. Import or create "
                "the prompt first, or bind another.",
            )
            continue
        for name in verdict.unknown_slots:
            result.add(
                PROMPT_SLOT_UNKNOWN,
                f"{where} maps slot '{name}', which prompt '{binding.prompt_ref}' does not "
                f"declare (declared: {', '.join(verdict.declared_slots) or 'none'}).",
            )
        for name in verdict.missing_required_slots:
            result.add(
                PROMPT_SLOT_MISSING,
                f"{where} does not map slot '{name}', which prompt '{binding.prompt_ref}' "
                "requires and has no default for.",
            )
    return result
