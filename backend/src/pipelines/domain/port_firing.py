"""PIPE_039: an edge from an output port that cannot fire.

A port may declare ``fires_when``: the configurations in
which it emits. An edge from an ordinary port whose rule is false in the step's saved
configuration would never carry data, and the step it feeds would wait on nothing, so a
save refuses it. Exclusive outcome ports (``exclusive_outputs``) are routed by the compiler
and an unfired outcome's edge is idle rather than broken, so they are not checked here.

The rule reads the configuration the handler receives (``runtime_configuration``), with
the parameters' defaults behind it, after derived parameters have been recomputed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from shared_utilities.node_conditions import ConditionError, fires

from .exclusive_outputs import exclusive_handles
from .runtime_config import runtime_configuration
from .validation import ValidationError

CODE = "PIPE_039"


def _outputs(definition: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    connections = definition.get("connections") if isinstance(definition, Mapping) else None
    if not isinstance(connections, Mapping):
        return []
    return [o for o in connections.get("outputs") or [] if isinstance(o, Mapping)]


def _first_field(rule: Any) -> str | None:
    """The first field a condition reads (its top-level name), else ``None``."""
    if not isinstance(rule, Mapping):
        return None
    if isinstance(rule.get("field"), str):
        return rule["field"].split(".")[0]
    for key in ("all", "any"):
        for part in rule.get(key) or []:
            if found := _first_field(part):
                return found
    return _first_field(rule.get("not"))


def _defaults(definition: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(p["name"]): p["default"]
        for p in definition.get("parameters") or []
        if isinstance(p, Mapping) and p.get("name") and p.get("default") is not None
    }


def validate_port_firing(
    nodes: Iterable[Any],
    edges: Iterable[Any],
    node_definitions: Mapping[str, Mapping[str, Any]],
) -> list[ValidationError]:
    """PIPE_039 for every edge leaving a port whose ``fires_when`` is false."""
    by_id = {n.instance_id: n for n in nodes}
    errors: list[ValidationError] = []
    for edge in edges:
        node = by_id.get(edge.source)
        if node is None:
            continue
        definition = node_definitions.get(node.node_type) or {}
        handle = edge.source_handle
        if handle in exclusive_handles(node.node_type):
            continue
        port = next((o for o in _outputs(definition) if o.get("name") == handle), None)
        if port is None:
            continue
        values = runtime_configuration(node.configuration)
        try:
            if fires(port, values, _defaults(definition)):
                continue
        except ConditionError:
            continue  # a malformed rule is G26's to refuse, never a save's
        rule = port.get("fires_when", port.get("firesWhen"))
        deciding = _first_field(rule)
        errors.append(
            ValidationError(
                CODE,
                f"'{node.alias}': output '{handle}' does not fire in this configuration"
                + (f" (set by '{deciding}')" if deciding else "")
                + "; remove the link or change the setting",
                instance_id=node.instance_id,
                field=deciding,
                field_scope="parameter" if deciding else None,
                params={"alias": node.alias, "port": handle, "field": deciding or ""},
            )
        )
    return errors
