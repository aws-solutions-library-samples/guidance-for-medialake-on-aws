"""Native Step Functions control states — pure domain logic, no AWS imports.

A FLOW-category node whose configuration names an explicit ``flow_type`` compiles
to a native control state (``Wait`` / ``Pass`` / ``Parallel`` / ``Map`` / ``Fail``)
instead of a Lambda Task. Today those are the ``delay`` node (``flow_type: wait``)
and the ``fail-execution`` node (``flow_type: fail``). A control state
runs no node code, so it writes no ``nodes/{instance_id}/output.json``.

Data must therefore pass *through* it. A node downstream of a control reads the
control's own inbound sources, and a node downstream of a control that has no
inbound sources (a delay placed straight after the trigger) is an entry node
whose ``input.json`` the trigger worker seeds. The ASL compiler
(``infra.sfn_generator``) and entry-node seeding (``domain.entry_nodes``) both use
this module, so they agree on which nodes are controls.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: ``flow_type`` values that compile to a native control state.
NATIVE_FLOW_TYPES: frozenset[str] = frozenset({"parallel", "map", "wait", "pass", "fail"})

#: The ``Error`` of the ``Fail`` state a ``fail-execution`` node compiles to. One
#: fixed name, so alarms and the step DLQ recognise a deliberate stop; the node's
#: own code travels in the ``Cause`` (``"<CODE>: <message>"``).
INTENTIONAL_STOP_ERROR = "PipelineStopped"

_FLOW_CATEGORY = "flow"
_CONDITIONAL_BRANCH_NODE_TYPE = "conditional-branch"
_MAP_ITEMS_NODE_TYPE = "map-items"
#: Execution patterns the compiler classifies before it looks at ``flow_type``
#: (``infra.sfn_generator._state_kind``): these never compile to a control state.
_NON_CONTROL_PATTERNS = frozenset(
    {"human_approval", "task_token", "agentcore", "ecs_fargate", "aws_batch"}
)


def is_native_control(node: Any) -> bool:
    """True when ``node`` compiles to a native control state, not a Lambda Task.

    Only a FLOW-categorised node carrying an *explicit* ``flow_type`` does. A FLOW
    Lambda node with no ``flow_type`` (send-email, generate-items, …) is a real
    action, a conditional-branch is a router, and ``map-items`` compiles to its
    own prepare/Map/finalize states. Mirrors ``infra.sfn_generator._state_kind``.
    """
    category = getattr(node, "category", None)
    category = getattr(category, "value", category)
    if str(category or "") != _FLOW_CATEGORY:
        return False
    if getattr(node, "node_type", "") in {_CONDITIONAL_BRANCH_NODE_TYPE, _MAP_ITEMS_NODE_TYPE}:
        return False
    pattern = getattr(node, "execution_pattern", None)
    if str(getattr(pattern, "value", pattern) or "") in _NON_CONTROL_PATTERNS:
        return False
    configuration = getattr(node, "configuration", None) or {}
    return configuration.get("flow_type") in NATIVE_FLOW_TYPES


def native_control_ids(nodes: Iterable[Any]) -> set[str]:
    """Instance ids of the nodes that compile to native control states."""
    return {str(n.instance_id) for n in nodes if is_native_control(n)}


def resolve_through_controls(
    inbound: dict[str, list[str]],
    controls: set[str],
) -> dict[str, list[str]]:
    """Replace each control in a node's inbound list by that control's own sources.

    Args:
        inbound: ``target → [source, …]`` in the order the caller wants kept
            (primary first). Sources outside ``inbound``'s keys are kept as-is.
        controls: Instance ids of native controls.

    Returns:
        ``target → [source, …]`` with every control replaced, recursively, by the
        sources feeding it, in place, without duplicates. A control with no
        sources contributes nothing, so its successor may end up with none.
    """
    resolved: dict[str, list[str]] = {}

    def sources_of(node: str, trail: frozenset[str]) -> list[str]:
        if node in resolved:
            return resolved[node]
        out: list[str] = []
        for source in inbound.get(node, []):
            if source in controls and source not in trail:
                expanded = sources_of(source, trail | {source})
            elif source in controls:
                expanded = []  # a cycle through controls (PIPE_006 refuses those)
            else:
                expanded = [source]
            for s in expanded:
                if s not in out:
                    out.append(s)
        resolved[node] = out
        return out

    for target in inbound:
        sources_of(target, frozenset({target}))
    return resolved
