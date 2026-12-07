"""Derived parameters are computed by the server on save.

A parameter declaring ``derived`` is never chosen: the first rule whose condition holds
gives its value, else ``otherwise``. The canvas computes the same value as you edit, but a
body saved through the API or a template carries whatever it carries (often nothing), and
the handler reads what is stored. So every create and update recomputes it here; where a
client sent something else, the server's value wins and is logged.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from shared_utilities.node_conditions import ConditionError, derive


def _defaults(parameters: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        str(p["name"]): p["default"]
        for p in parameters
        if isinstance(p, Mapping) and p.get("name") and p.get("default") is not None
    }


def apply_derived(nodes: Iterable[Any], definitions: Mapping[str, Mapping[str, Any]]) -> list[dict]:
    """Write each node's derived parameters into its configuration.

    Returns one record per value the client had set differently (node, parameter,
    client value, server value), for the caller to log. A spec that does not parse is
    skipped: the manifest gate (G25) refuses those, and a save must not fail on one.
    """
    overridden: list[dict] = []
    for node in nodes:
        definition = definitions.get(node.node_type) or {}
        parameters = [p for p in definition.get("parameters") or [] if isinstance(p, Mapping)]
        specs = [
            (p["name"], p["derived"]) for p in parameters if p.get("derived") and p.get("name")
        ]
        if not specs:
            continue
        configuration = dict(node.configuration or {})
        defaults = _defaults(parameters)
        for name, spec in specs:
            try:
                value, _reason = derive(spec, configuration, defaults)
            except ConditionError:
                continue
            sent = configuration.get(name)
            if sent is not None and sent != value:
                overridden.append(
                    {
                        "instance_id": node.instance_id,
                        "node_type": node.node_type,
                        "parameter": name,
                        "client_value": sent,
                        "server_value": value,
                    }
                )
            configuration[name] = value
        node.configuration = configuration
    return overridden
