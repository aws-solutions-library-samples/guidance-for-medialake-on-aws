"""Node settings against each node's catalog config schema (PIPE_035) — pure Python.

``POST /pipelines/validate`` checked the graph but never a node's own settings: a node
missing a required setting, or holding a value its parameter forbids, passed and only
failed at deploy or at run time. This checks each node's ``configuration`` against the
``config_schema`` its catalog version declares.

What it deliberately does NOT flag, so it never fails a pipeline the platform runs fine:

* a required parameter that has a ``default`` (the default applies), that is wired
  (its value arrives on a connection, not in the settings), or that is shown only
  under a condition (``visible_when``);
* a number or integer written as a numeric string (``"4096"``), which the canvas and
  the runtime both accept;
* a value filled in at run time: a ``{{nodes.…}}`` / ``{{prev.…}}`` reference or a
  ``${variable}`` template placeholder, whatever the parameter's declared type (checked
  against all 603 shipped pipeline templates, where these are most of the settings);
* a value a composite rule (``oneOf`` / ``anyOf``) refuses: which branch was meant is
  not knowable from the error, so the message could only mislead;
* the canvas's own bookkeeping keys (``label`` and anything starting with ``__``).

The schema is the catalog's derived JSON Schema (``shared_utilities.parameters
.generate_config_schema``), draft-07, with no ``additionalProperties: false``.
"""

from __future__ import annotations

import copy
import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

import jsonschema
from domain.runtime_config import runtime_configuration
from domain.validation import ValidationError

from shared_utilities import node_conditions

CODE = "PIPE_035"

logger = logging.getLogger(__name__)

#: Schema keywords whose value is a number. The catalog API sends them as strings
#: (DynamoDB Decimals serialized), and jsonschema then compares a number with a string.
_NUMERIC_KEYWORDS = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "minProperties",
        "maxProperties",
    }
)


def _number(value: str) -> int | float:
    number = float(value)
    return int(number) if number.is_integer() else number


def _numeric_keywords(node: Any) -> Any:
    """The schema with numeric values that arrived as strings made numbers again.

    Bounds always, and the ``enum`` / ``const`` of a schema whose ``type`` is numeric: the
    catalog sends a select parameter's options as strings too (``"enum": ["44100",
    "48000"]`` beside ``"type": "integer"``), so a configured ``48000`` failed as "not one
    of the allowed options". A string-typed enum keeps its strings.
    """
    if isinstance(node, list):
        return [_numeric_keywords(v) for v in node]
    if not isinstance(node, dict):
        return node
    types = node.get("type")
    types = types if isinstance(types, list) else [types]
    numeric_type = any(t in ("integer", "number") for t in types) and "string" not in types
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _NUMERIC_KEYWORDS and isinstance(value, str) and _NUMERIC.match(value):
            out[key] = _number(value)
        elif numeric_type and key == "enum" and isinstance(value, list):
            out[key] = [
                _number(v) if isinstance(v, str) and _NUMERIC.match(v) else v for v in value
            ]
        elif numeric_type and key == "const" and isinstance(value, str) and _NUMERIC.match(value):
            out[key] = _number(value)
        else:
            out[key] = _numeric_keywords(value)
    return out


_NUMERIC = re.compile(r"^\s*-?\d+(\.\d+)?\s*$")

#: jsonschema validator → the rule the client words (``ERRORS.PIPE_035.<RULE>``).
_RULE = {
    "required": "REQUIRED",
    "enum": "NOT_AN_OPTION",
    "type": "WRONG_TYPE",
    "minimum": "BELOW_MINIMUM",
    "maximum": "ABOVE_MAXIMUM",
    "exclusiveMinimum": "BELOW_MINIMUM",
    "exclusiveMaximum": "ABOVE_MAXIMUM",
    "minLength": "TOO_SHORT",
    "maxLength": "TOO_LONG",
    "pattern": "BAD_FORMAT",
    "minItems": "TOO_FEW",
    "maxItems": "TOO_MANY",
}

#: jsonschema validator → the phrase the message uses.
_WHAT = {
    "required": "is required",
    "enum": "is not one of the allowed options",
    "type": "has the wrong type",
    "minimum": "is below the minimum",
    "maximum": "is above the maximum",
    "exclusiveMinimum": "is below the minimum",
    "exclusiveMaximum": "is above the maximum",
    "minLength": "is too short",
    "maxLength": "is too long",
    "pattern": "does not match the expected format",
    "minItems": "has too few items",
    "maxItems": "has too many items",
}


def _get(mapping: Mapping[str, Any] | None, *names: str) -> Any:
    """The first present key: catalog payloads arrive snake_case or camelCase."""
    for name in names:
        if mapping and name in mapping:
            return mapping[name]
    return None


def _required_without_fallback(parameters: Iterable[Mapping[str, Any]]) -> set[str]:
    """Required parameters the settings must actually carry."""
    names: set[str] = set()
    for p in parameters or []:
        if not p.get("required"):
            continue
        if p.get("default") is not None:
            continue
        mode = _get(p, "input_mode", "inputMode")
        if mode not in (None, "config"):
            continue
        if _get(p, "visible_when", "visibleWhen"):
            continue
        names.add(str(p.get("name")))
    return names


_RUNTIME_VALUE = re.compile(r"\{\{.*\}\}|\$\{[^}]+\}", re.S)


def _tolerated(error: jsonschema.ValidationError) -> bool:
    """An error the platform does not treat as one (see the module docstring)."""
    if error.validator in ("oneOf", "anyOf"):
        return True
    if isinstance(error.instance, str) and _RUNTIME_VALUE.search(error.instance):
        return True
    if error.validator != "type":
        return False
    expected = error.validator_value
    expected = expected if isinstance(expected, list) else [expected]
    return (
        isinstance(error.instance, str)
        and bool(_NUMERIC.match(error.instance))
        and any(t in ("number", "integer") for t in expected)
    )


def _field(error: jsonschema.ValidationError) -> str:
    if error.validator == "required":
        # "'prompt' is a required property" → the missing property's name.
        match = re.match(r"'([^']+)'", error.message)
        if match:
            return ".".join([*map(str, error.absolute_path), match.group(1)])
    return ".".join(str(p) for p in error.absolute_path) or "settings"


def _defaults(parameters: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        str(p.get("name")): p.get("default")
        for p in parameters or []
        if isinstance(p, Mapping) and p.get("default") is not None
    }


def _holds(rule: Any, values: Mapping[str, Any], defaults: Mapping[str, Any]) -> bool | None:
    """A condition's verdict, or ``None`` for a rule that does not parse (never an error)."""
    try:
        return node_conditions.evaluate(rule, values, defaults)
    except node_conditions.ConditionError:
        return None


def _inapplicable(parameters: Iterable[Mapping[str, Any]], values: Mapping[str, Any]) -> set[str]:
    """Top-level parameters whose ``applies_when`` is false: read-only facts in the panel.

    Their values stay in the configuration (switching back restores them), but neither
    pass checks them: the user cannot edit a field the panel shows as "Not used".
    """
    defaults = _defaults(parameters)
    out: set[str] = set()
    for p in parameters or []:
        rule = _get(p, "applies_when", "appliesWhen")
        if rule is not None and _holds(rule, values, defaults) is False:
            out.add(str(p.get("name")))
    return out


def _empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    return isinstance(value, list) and not value


def _conditional_required(
    parameters: Iterable[Mapping[str, Any]],
    values: Mapping[str, Any],
    skip: set[str],
    prefix: str = "",
) -> list[str]:
    """Dotted names of ``required_when`` parameters whose rule holds and whose value is empty.

    A group's children are checked against the group's own value; an ``array`` group's
    every item, with its index in the path. A ``{{…}}`` / ``${…}`` value is resolved at run
    time and is never empty here.
    """
    defaults = _defaults(parameters)
    missing: list[str] = []
    for p in parameters or []:
        name = str(p.get("name"))
        if name in skip:
            continue
        mode = _get(p, "input_mode", "inputMode")
        if mode not in (None, "config"):
            continue
        rule = _get(p, "applies_when", "appliesWhen")
        if rule is not None and _holds(rule, values, defaults) is False:
            continue
        children = p.get("children")
        if p.get("type") == "group" and isinstance(children, list):
            own = values.get(name)
            items = own if isinstance(own, list) else [own]
            for i, item in enumerate(items):
                if not isinstance(item, Mapping):
                    continue
                where = f"{prefix}{name}." if not isinstance(own, list) else f"{prefix}{name}.{i}."
                missing.extend(_conditional_required(children, item, set(), where))
            continue
        rule = _get(p, "required_when", "requiredWhen")
        if rule is None or p.get("required") or _holds(rule, values, defaults) is not True:
            continue
        value = values.get(name, defaults.get(name))
        if isinstance(value, str) and _RUNTIME_VALUE.search(value):
            continue
        if _empty(value):
            missing.append(f"{prefix}{name}")
    return missing


def _error(node: Any, field: str, validator: str) -> ValidationError:
    what = _WHAT.get(validator, "is not valid")
    return ValidationError(
        CODE,
        f"'{node.alias}': setting '{field}' {what}",
        instance_id=node.instance_id,
        field=field,
        field_scope="parameter",
        params={"alias": str(node.alias), "field": field, "rule": _RULE.get(validator, "INVALID")},
    )


def validate_node_settings(
    nodes: Iterable[Any], node_definitions: Mapping[str, Mapping[str, Any]]
) -> list[ValidationError]:
    """PIPE_035 errors for every node whose settings break its catalog schema.

    ``nodes`` are domain ``NodeConfig``s; ``node_definitions`` maps node type to the
    catalog definition the graph was validated against. A node with no definition (an
    unknown type, already PIPE_014) or no schema is skipped.
    """
    errors: list[ValidationError] = []
    for node in nodes:
        definition = node_definitions.get(node.node_type)
        schema = _get(definition, "config_schema", "configSchema")
        if not isinstance(schema, dict) or not schema:
            continue
        schema = _numeric_keywords(copy.deepcopy(schema))
        parameters = _get(definition, "parameters") or []
        settings = runtime_configuration(node.configuration)
        skip = _inapplicable(parameters, settings)
        must = _required_without_fallback(parameters) - skip
        declared = set(schema.get("required") or [])
        schema["required"] = sorted(declared & must) if declared else sorted(must)
        if not schema["required"]:
            schema.pop("required")
        checked = {k: v for k, v in settings.items() if k not in skip}

        try:
            found = sorted(
                jsonschema.Draft7Validator(schema).iter_errors(checked),
                key=str,
            )
        except Exception:  # noqa: BLE001 — a schema the validator cannot run is not the author's error
            # A malformed catalog schema must never fail the whole validation; the
            # node is reported as unchecked in the log and the graph checks still answer.
            logger.warning(
                "Node settings not checked: the catalog schema could not be applied",
                extra={"node_type": node.node_type, "instance_id": node.instance_id},
                exc_info=True,
            )
            continue
        seen: set[str] = set()
        for error in found:
            if _tolerated(error):
                continue
            field = _field(error)
            if field in seen:
                continue
            seen.add(field)
            errors.append(_error(node, field, str(error.validator)))
        # `required_when` is a pass of its own: the schema's `required` list cannot
        # express a condition, and checks presence only.
        for field in _conditional_required(parameters, settings, skip):
            if field not in seen:
                seen.add(field)
                errors.append(_error(node, field, "required"))
    return errors
