"""Import-time structural substitution of template variables.

This is the *other* variable system. A template variable does not inject a value
into a rendered body — it rewrites a structural field of the prompt before the
prompt is ever rendered. ``substitute_into`` names that field with a pointer:

    segments[0].template_body
    output_contract.schema_ref.block_id
    invocation_context.guardrail_ref
    metadata.recommended_max_tokens

Substitution happens once, at publish (and on preview), and the result is what
gets frozen into the version. That is what makes the system *structural*: after
publish there is no template variable left to resolve, only the shape it chose.

Kept separate from the renderer on purpose. The renderer must stay a pure
function of (content, slot values); if structural rewriting happened at render
time, two invocations of the same published version could differ in shape, and
the version would no longer be immutable in any meaningful sense.

Pure Python, no AWS imports.

"""

from __future__ import annotations

import re
from typing import Any

from domain.errors import VariableSystemOverlapError
from domain.models import PromptContent, TemplateVariable

_SEGMENT_KEY = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)\[(\d+)\]$")


def apply_template_variables(content: PromptContent) -> PromptContent:
    """Return a copy of ``content`` with every bound template variable applied.

    Variables with no bound value are left alone — the binding gate decides
    whether an unbound required variable is fatal, and ``awaiting_bindings``
    reports it to the caller either way.

    Raises :class:`VariableSystemOverlapError` (PROMPTS-019) when a pointer does
    not address a real structural field, because a silently-ignored pointer would
    publish a prompt whose author believes it was parameterized.
    """
    if not content.template_variables:
        return content

    payload = content.model_dump(mode="json")
    for var in content.template_variables:
        if var.value is None:
            continue
        _assign(payload, var, var.value)

    return type(content).model_validate(payload)


def _assign(payload: dict[str, Any], var: TemplateVariable, value: Any) -> None:
    """Write ``value`` into ``payload`` at the variable's pointer."""
    parts = [part for part in var.substitute_into.split(".") if part]
    if not parts:
        raise VariableSystemOverlapError(
            f"Template variable '{var.name}' has an empty substituteInto pointer"
        )

    cursor: Any = payload
    for part in parts[:-1]:
        cursor = _descend(cursor, part, var)
    # ``metadata`` is an open bag with no declared keys, so a pointer into it
    # creates the key. Everywhere else a pointer must address an existing field:
    # there the key set is fixed, so an unknown key is a typo, and silently
    # creating it would publish a prompt the author believes is parameterized.
    _write(cursor, parts[-1], value, var, allow_create=parts[0] == "metadata")


def _descend(cursor: Any, part: str, var: TemplateVariable) -> Any:
    """Follow one pointer segment, which may carry an ``[index]`` suffix."""
    match = _SEGMENT_KEY.match(part)
    if match:
        key, raw_index = match.group(1), int(match.group(2))
        collection = _child(cursor, key, var)
        if not isinstance(collection, list) or raw_index >= len(collection):
            raise VariableSystemOverlapError(
                f"Template variable '{var.name}' points at '{var.substitute_into}', but "
                f"'{key}[{raw_index}]' does not exist"
            )
        return collection[raw_index]
    return _child(cursor, part, var)


def _child(cursor: Any, key: str, var: TemplateVariable) -> Any:
    if not isinstance(cursor, dict) or key not in cursor:
        raise VariableSystemOverlapError(
            f"Template variable '{var.name}' points at '{var.substitute_into}', which is "
            f"not a field of this prompt ('{key}' not found)"
        )
    return cursor[key]


def _write(
    cursor: Any,
    part: str,
    value: Any,
    var: TemplateVariable,
    *,
    allow_create: bool = False,
) -> None:
    match = _SEGMENT_KEY.match(part)
    if match:
        key, index = match.group(1), int(match.group(2))
        collection = _child(cursor, key, var)
        if not isinstance(collection, list) or index >= len(collection):
            raise VariableSystemOverlapError(
                f"Template variable '{var.name}' points at '{var.substitute_into}', but "
                f"'{key}[{index}]' does not exist"
            )
        collection[index] = value
        return

    if allow_create and isinstance(cursor, dict):
        cursor[part] = value
        return

    if not isinstance(cursor, dict) or part not in cursor:
        raise VariableSystemOverlapError(
            f"Template variable '{var.name}' points at '{var.substitute_into}', which is "
            f"not a field of this prompt ('{part}' not found)"
        )
    cursor[part] = value
