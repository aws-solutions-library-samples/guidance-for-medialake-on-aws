"""Manifest defaults for the parameters a node's stored settings leave out — pure Python.

The settings panel shows a parameter's manifest ``default`` when the node holds no
value, and saves only what differs from it: an absent value reads as the default, as
conditions (``shared_utilities.node_conditions.read_field``) and the settings check
read it. The compiled state machine baked only the stored values into each node's
``context.config``, so a parameter left at its default reached the handler as missing
and the handler's own fallback (often ``None``) ran instead of the value the panel
showed. The compiler fills them in here, so the handler receives what the panel showed.

Which parameters are filled:

* top-level parameters with a non-null ``default`` whose name is ABSENT from the
  configuration. A present key is never replaced, ``None`` and ``""`` included: the
  condition evaluator treats a present key as the value, whatever it holds, so the
  handler must see the same;
* the operator's own settings only (``input_mode`` ``config``, or unset). A ``wired``
  or ``either`` parameter may arrive on a connection, and a default in the settings
  would shadow it;
* not a parameter whose ``visible_when`` or ``applies_when`` is false for these
  settings: the panel does not offer it, so it shows no default to honour. A rule that
  does not parse is ignored, as the settings check ignores it.

``Decimal`` defaults (the catalog's DynamoDB records) become ``int`` / ``float``, so the
definition serializes as JSON.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from shared_utilities import node_conditions

#: ``input_mode`` values for a parameter the operator sets in the settings form.
_CONFIG_MODES = (None, "config")


def _get(mapping: Mapping[str, Any], *names: str) -> Any:
    """The first present key: catalog payloads arrive snake_case or camelCase."""
    for name in names:
        if name in mapping:
            return mapping[name]
    return None


def _plain(value: Any) -> Any:
    """``value`` with every ``Decimal`` made an ``int`` (integral) or ``float``."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _declared(parameters: Iterable[Any] | None) -> list[Mapping[str, Any]]:
    return [p for p in parameters or [] if isinstance(p, Mapping) and p.get("name")]


def _hidden(rule: Any, values: Mapping[str, Any], defaults: Mapping[str, Any]) -> bool:
    """Whether a ``visible_when`` / ``applies_when`` rule is false for these values."""
    if rule is None:
        return False
    try:
        return node_conditions.evaluate(rule, values, defaults) is False
    except node_conditions.ConditionError:
        return False


def with_parameter_defaults(
    configuration: Mapping[str, Any] | None, parameters: Iterable[Any] | None
) -> dict[str, Any]:
    """``configuration`` with each absent, applicable parameter's manifest default added.

    ``parameters`` is the node version's declared parameter list. Stored values are
    returned unchanged; the result is a new dict.
    """
    values = dict(configuration or {})
    declared = _declared(parameters)
    defaults = {str(p["name"]): p["default"] for p in declared if p.get("default") is not None}
    filled = dict(values)
    for p in declared:
        name = str(p["name"])
        if name in values or name not in defaults:
            continue
        if _get(p, "input_mode", "inputMode") not in _CONFIG_MODES:
            continue
        if _hidden(_get(p, "visible_when", "visibleWhen"), values, defaults):
            continue
        if _hidden(_get(p, "applies_when", "appliesWhen"), values, defaults):
            continue
        filled[name] = _plain(defaults[name])
    return filled
