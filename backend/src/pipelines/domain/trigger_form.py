"""Trigger-form declarations and the values a run supplies for them — pure.

A manual trigger may declare a ``trigger_form[]``: the parameters a person fills
in when starting the pipeline from the Asset Bin. Each field is
``{name, type, label, required?, default?, options?, description?}``, with
``type`` one of :data:`FIELD_TYPES`. The values arrive on
``POST /pipelines/run-groups`` as ``triggerFormValues`` and reach nodes as
``{{nodes.<trigger_alias>.output.params.<name>}}``.

This module answers two questions for the API:

* :func:`validate_trigger_form_values` — are the submitted values acceptable
  for the declaration? Required fields present, no undeclared keys, ``select``
  values among the options, ``multiselect`` values a list of options,
  ``number`` numeric, ``boolean`` boolean. A ``text`` / ``textarea`` / ``json``
  field accepts any JSON value (the historical behaviour; a dict in a text
  field is masked for secrets, not refused).
* :func:`apply_trigger_form_defaults` — the values the run should actually
  carry: submitted values, plus declared defaults for fields the caller
  omitted, with a lone string normalised to a one-item list for a
  ``multiselect``. Applying defaults server-side means a node's
  ``?? default`` is a backstop, not the only place the default lives.

The declaration itself is checked by :func:`validate_trigger_form_declaration`
so a malformed field is refused at deploy time rather than confusing every run.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "FIELD_TYPES",
    "OPTION_TYPES",
    "apply_trigger_form_defaults",
    "declared_fields",
    "validate_trigger_form_declaration",
    "validate_trigger_form_values",
]

#: Every field type the Bin's TriggerForm renders.
FIELD_TYPES: frozenset[str] = frozenset(
    {"text", "textarea", "json", "number", "boolean", "select", "multiselect"}
)
#: Types whose value must come from ``options[]``.
OPTION_TYPES: frozenset[str] = frozenset({"select", "multiselect"})

_EMPTY = (None, "", [], {})


def declared_fields(declaration: Any) -> list[dict[str, Any]]:
    """The well-formed fields of a declaration (dicts with a non-empty ``name``)."""
    if not isinstance(declaration, list):
        return []
    return [f for f in declaration if isinstance(f, dict) and f.get("name")]


def _option_values(field: dict[str, Any]) -> list[str]:
    options = field.get("options")
    if not isinstance(options, list):
        return []
    values: list[str] = []
    for option in options:
        if isinstance(option, dict) and option.get("value") is not None:
            values.append(str(option["value"]))
        elif isinstance(option, str):
            values.append(option)
    return values


def validate_trigger_form_declaration(declaration: Any) -> list[str]:
    """Problems with a ``trigger_form[]`` declaration (empty when well-formed)."""
    errors: list[str] = []
    if declaration in (None, []):
        return errors
    if not isinstance(declaration, list):
        return ["trigger_form must be a list of fields"]
    seen: set[str] = set()
    for index, field in enumerate(declaration):
        where = f"trigger_form[{index}]"
        if not isinstance(field, dict):
            errors.append(f"{where} must be an object")
            continue
        name = field.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{where} needs a non-empty 'name'")
            continue
        if name in seen:
            errors.append(f"{where} repeats the field name {name!r}")
        seen.add(name)
        ftype = field.get("type")
        if ftype not in FIELD_TYPES:
            errors.append(
                f"{where} ({name!r}) has unknown type {ftype!r}; one of {sorted(FIELD_TYPES)}"
            )
            continue
        if not isinstance(field.get("label"), str) or not field["label"].strip():
            errors.append(f"{where} ({name!r}) needs a 'label'")
        if ftype in OPTION_TYPES and not _option_values(field):
            errors.append(f"{where} ({name!r}) is a {ftype} and needs options[]")
        default = field.get("default", field.get("defaultValue"))
        if default not in (None, ""):
            problem = _check_value(field, default)
            if problem:
                errors.append(f"{where} ({name!r}) default {problem}")
    return errors


def _check_value(field: dict[str, Any], value: Any) -> str | None:
    """Why ``value`` is not acceptable for ``field``, or ``None``."""
    ftype = field.get("type")
    if ftype == "select":
        allowed = _option_values(field)
        if not isinstance(value, str) or value not in allowed:
            return f"must be one of {allowed}, got {value!r}"
    elif ftype == "multiselect":
        allowed = _option_values(field)
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
            return f"must be a list of options from {allowed}, got {value!r}"
        bad = [v for v in items if v not in allowed]
        if bad:
            return f"has values {bad} not among the options {allowed}"
        if len(set(items)) != len(items):
            return "repeats a value"
    elif ftype == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            return f"must be a number, got {value!r}"
    elif ftype == "boolean":
        if not isinstance(value, bool):
            return f"must be true or false, got {value!r}"
    return None


def validate_trigger_form_values(
    declaration: list[dict[str, Any]], values: dict[str, Any]
) -> list[str]:
    """Validate submitted values against the declared trigger form.

    Returns a list of error strings (empty when valid). Enforces:

    - required fields present and non-empty;
    - submitted keys limited to the declared closed set (when a declaration
      exists) — unknown keys are rejected, keeping the record's frozen
      parameters exactly the declared vocabulary;
    - typed fields hold a value of their type: a ``select`` value is one of the
      options, a ``multiselect`` value is a list of options, a ``number`` is
      numeric and a ``boolean`` is boolean.

    Values are stored via ``mask_secrets`` so a secret-looking key never
    persists in clear (the caller's job, after this check).
    """
    errors: list[str] = []
    fields = declared_fields(declaration)
    declared_names = {f["name"] for f in fields}

    for field in fields:
        name = field["name"]
        value = values.get(name)
        if field.get("required") and value in _EMPTY:
            errors.append(f"Missing required trigger-form field '{name}'")
            continue
        if value in _EMPTY:
            continue
        problem = _check_value(field, value)
        if problem:
            errors.append(f"Trigger-form field '{name}' {problem}")

    if declared_names:
        for key in values:
            if key not in declared_names:
                errors.append(f"Unknown trigger-form field '{key}'")
    return errors


def apply_trigger_form_defaults(
    declaration: list[dict[str, Any]], values: dict[str, Any]
) -> dict[str, Any]:
    """The values a run carries: submitted + declared defaults, normalised.

    A ``multiselect`` submitted as one string becomes a one-item list, so a
    node reading the parameter always sees a list. Defaults fill only fields
    the caller omitted (or sent empty). Keys outside the declaration pass
    through untouched — validation has already decided whether they may.
    """
    out: dict[str, Any] = dict(values)
    for field in declared_fields(declaration):
        name = field["name"]
        value = out.get(name)
        if value in _EMPTY:
            default = field.get("default", field.get("defaultValue"))
            if default in (None, ""):
                out.pop(name, None)
                continue
            value = default
        if field.get("type") == "multiselect" and isinstance(value, str):
            value = [value]
        out[name] = value
    return out
