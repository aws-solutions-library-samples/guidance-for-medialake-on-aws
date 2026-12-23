"""Prompt bindings — the contract between a node's ``variables`` map and its prompt.

A node that runs a prompt stores ``{"prompt": {"promptId": <ref>, "range": "^2"},
"variables": {name: "{{path}}"}}``. Nothing about that
binding is checked by the node manifest: ``variables`` is an open object, and the
prompt's declared variables live in another service. So a variable renamed on
either side, or a required one never mapped, was not an error anywhere.

This module is the pure half of closing that gap. It collects every binding a
pipeline declares — from every node parameter of type ``prompt_reference``,
whatever its name — including the variables a node fills *itself*
(``supplied_variables`` in its manifest), and turns the Prompt Service's
verdict into pipeline validation errors:

* ``PIPE_018`` — the prompt the node names does not exist in this tenant (or is
  archived), or the label or range does not resolve.
* ``PIPE_019`` — the node maps a variable the prompt does not declare.
* ``PIPE_020`` — the prompt requires a variable the node never maps.
* ``PIPE_021`` — the node's model cannot run the prompt (the fit check).

The verdict itself comes from ``POST /prompts/{ref}/bindings/validate`` through
``infra.prompts_gateway``, which also writes the binding row synchronously when the
pipeline id is known; this module never does I/O.

"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from domain.models import NodeConfig
from domain.validation import ValidationResult

__all__ = [
    "PROMPT_BINDING_INVALID",
    "PROMPT_MODEL_FIT",
    "PROMPT_NOT_FOUND",
    "PROMPT_VARIABLE_MISSING",
    "PROMPT_VARIABLE_UNKNOWN",
    "BindingVerdict",
    "PromptBinding",
    "PromptBindingResolver",
    "collect_prompt_bindings",
    "validate_prompt_bindings",
]

PROMPT_NOT_FOUND = "PIPE_018"
PROMPT_VARIABLE_UNKNOWN = "PIPE_019"
PROMPT_VARIABLE_MISSING = "PIPE_020"
PROMPT_MODEL_FIT = "PIPE_021"
#: The Prompt Service refused the binding as invalid (400/422): node settings the author
#: must change, reported with the same code as other invalid node settings.
PROMPT_BINDING_INVALID = "PIPE_035"

#: Kept for callers of the former names.
PROMPT_SLOT_UNKNOWN = PROMPT_VARIABLE_UNKNOWN
PROMPT_SLOT_MISSING = PROMPT_VARIABLE_MISSING


@dataclass(frozen=True)
class PromptBinding:
    """One node's binding to one prompt, as the pipeline declares it."""

    instance_id: str
    node_alias: str
    node_type: str
    #: The parameter of type ``prompt_reference`` the binding came from.
    parameter: str
    #: The reference exactly as stored (id or slug).
    prompt_ref: str
    range: str | None = None
    label: str | None = None
    version: str | None = None
    #: Inline content: validated through the compile route, never a row.
    inline: Mapping[str, Any] | None = None
    #: Variable names the node supplies — the ``variables`` map keys plus the
    #: variables the node fills itself (``supplied_variables``).
    variable_names: tuple[str, ...] = ()
    #: The subset of ``variable_names`` the node fills itself. A node may supply more
    #: than one prompt uses (``content-routing-classify`` serves two prompts with
    #: different variable sets), so an undeclared SUPPLIED name is not an authoring
    #: error: the node sends only what the prompt declares.
    supplied_names: frozenset[str] = frozenset()
    #: The node's own model reference, for the fit check.
    model: Mapping[str, Any] | str | None = None

    @property
    def prompt_alias(self) -> str | None:  # pragma: no cover - compatibility shim
        return self.label

    @property
    def slot_names(self) -> tuple[str, ...]:  # pragma: no cover - compatibility shim
        return self.variable_names


@dataclass(frozen=True)
class BindingVerdict:
    """What the Prompt Service said about one binding."""

    found: bool
    #: The Prompt Service rejected the binding request itself (400/422); ``detail`` is
    #: its message. ``found`` stays True: the prompt was not shown to be missing.
    invalid: bool = False
    unknown_variables: tuple[str, ...] = ()
    missing_required_variables: tuple[str, ...] = ()
    #: Free text for the not-found case (the service's own message), so the error
    #: says WHY rather than just that.
    detail: str = ""
    resolved_against: str = "version"
    resolved_version: str | None = None
    declared_variables: tuple[str, ...] = field(default_factory=tuple)
    #: The fit verdict against the node's model, when a model was given.
    fit_verdict: str | None = None
    fit_reason: str = ""
    update_available: bool = False

    @property
    def unknown_slots(self) -> tuple[str, ...]:  # pragma: no cover - compatibility shim
        return self.unknown_variables

    @property
    def missing_required_slots(self) -> tuple[str, ...]:  # pragma: no cover
        return self.missing_required_variables


#: Answers "given this binding, what does the prompt say?" — the injected I/O.
PromptBindingResolver = Callable[[PromptBinding], BindingVerdict]


def _supplied_variables(definition: Mapping[str, Any] | None) -> set[str]:
    """Variables the node fills at execution without the author mapping them.

    Read from the manifest's ``supplied_variables`` list (``suppliedVariables`` on the
    API wire, snake-cased by the catalog client): ``[{name, type, purpose}]``.
    """
    raw = (definition or {}).get("supplied_variables") or (definition or {}).get(
        "suppliedVariables"
    )
    if not isinstance(raw, list):
        return set()
    return {
        str(v["name"]).strip()
        for v in raw
        if isinstance(v, dict) and isinstance(v.get("name"), str) and v["name"].strip()
    }


def _prompt_reference_parameters(definition: Mapping[str, Any] | None) -> list[str]:
    """Names of the node's parameters of type ``prompt_reference``.

    Falls back to ``prompt`` when the definition is unknown, which is the parameter
    every shipped prompt-using node declares.
    """
    params = (definition or {}).get("parameters")
    names: list[str] = []
    if isinstance(params, list):
        for param in params:
            if isinstance(param, dict) and param.get("type") == "prompt_reference":
                name = param.get("name")
                if isinstance(name, str) and name:
                    names.append(name)
    return names or ["prompt"]


def _reference(prompt: Mapping[str, Any]) -> tuple[str | None, str | None, str | None, str | None]:
    """``(ref, range, label, version)`` from a stored prompt reference."""
    ref = prompt.get("promptId") or prompt.get("prompt_id") or prompt.get("slug")
    if not isinstance(ref, str) or not ref.strip():
        return None, None, None, None

    def text(key: str) -> str | None:
        value = prompt.get(key)
        return value if isinstance(value, str) and value.strip() else None

    return ref.strip(), text("range"), text("label"), text("version")


def collect_prompt_bindings(
    nodes: list[NodeConfig],
    node_definitions: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[PromptBinding]:
    """Every prompt binding in ``nodes``, in node order.

    A binding is collected from every parameter of type ``prompt_reference``.
    A reference naming no prompt is not a binding; a ``variables`` value that is not
    a map contributes no names. Inline prompts (``{inline: …}``) are collected with
    ``inline`` set so they are validated, but never written as rows.
    """
    definitions = node_definitions or {}
    bindings: list[PromptBinding] = []
    for node in nodes:
        config = node.configuration or {}
        definition = definitions.get(node.node_type)
        for parameter in _prompt_reference_parameters(definition):
            prompt = config.get(parameter)
            if not isinstance(prompt, dict):
                continue
            inline = prompt.get("inline")
            ref, range_, label, version = _reference(prompt)
            if ref is None and not isinstance(inline, dict):
                continue
            variables = config.get("variables")
            names = set(variables.keys()) if isinstance(variables, dict) else set()
            supplied = _supplied_variables(definition)
            names |= supplied
            model = config.get("model")
            bindings.append(
                PromptBinding(
                    instance_id=node.instance_id,
                    node_alias=node.alias,
                    node_type=node.node_type,
                    parameter=parameter,
                    prompt_ref=ref or "",
                    range=range_,
                    label=label,
                    version=version,
                    inline=inline if isinstance(inline, dict) else None,
                    variable_names=tuple(sorted(names)),
                    supplied_names=frozenset(supplied),
                    model=model if isinstance(model, (dict, str)) and model else None,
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
        label = "inline prompt" if binding.inline is not None else f"prompt '{binding.prompt_ref}'"
        verdict = resolve(binding)
        if verdict.invalid:
            result.add(
                PROMPT_BINDING_INVALID,
                f"{where} binds {label}, and the Prompt Service rejected the binding: "
                f"{verdict.detail}",
            )
            continue
        if not verdict.found:
            result.add(
                PROMPT_NOT_FOUND,
                f"{where} binds {label}, which does not resolve in this "
                f"tenant{': ' + verdict.detail if verdict.detail else ''}. Import or create "
                "the prompt first, check the label or range, or bind another.",
            )
            continue
        for name in verdict.unknown_variables:
            if name in binding.supplied_names:
                continue  # the node fills it only when the prompt asks; not an author's mapping
            result.add(
                PROMPT_VARIABLE_UNKNOWN,
                f"{where} maps variable '{name}', which {label} does not declare "
                f"(declared: {', '.join(verdict.declared_variables) or 'none'}).",
            )
        for name in verdict.missing_required_variables:
            result.add(
                PROMPT_VARIABLE_MISSING,
                f"{where} does not map variable '{name}', which {label} requires and has "
                "no default for.",
            )
        if verdict.fit_verdict == "cannot_run":
            result.add(
                PROMPT_MODEL_FIT,
                f"{where}: the node's model cannot run {label}"
                f"{': ' + verdict.fit_reason if verdict.fit_reason else ''}.",
            )
    return result
