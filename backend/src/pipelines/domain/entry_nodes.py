"""Which nodes a run's subject is seeded into, derived from the GRAPH.

The trigger worker seeds ``input.json`` for a graph's entry nodes. Getting that set
wrong is invisible at deploy time and nearly invisible at runtime, so it is computed
here from the edges and validated, rather than read off the authored node array.

What this replaces
------------------
``FIRST_INSTANCE_ID = non_trigger_nodes[0].instance_id`` — the first element of
``pipeline.configuration.nodes``, which is AUTHORING order. It never looked at an edge.
Meanwhile the ASL compiler computes entry-ness properly and independently from the
edges, and nothing reconciled the two, so they agreed only when the author happened to
place the graph's entry node first in the array.

Two consequences, both silent:

* Two pipelines with the same shape but a different array order seeded different nodes.
  The real entry node then read no ``input.json``, the middleware defaulted it to an
  EMPTY input and proceeded, and the run completed against nothing.
* A trigger fanning out to two roots only ever seeded one of them — always.
"""

from __future__ import annotations

from typing import Any

from .native_controls import native_control_ids, resolve_through_controls

__all__ = ["EntryNodeError", "assert_subject_satisfiable", "entry_instance_ids"]


class EntryNodeError(ValueError):
    """A graph has no reachable entry node, so no run of it could ever receive input."""


def _instance_id(node: Any) -> str:
    return str(getattr(node, "instance_id", "") or "")


def _edge_ends(edge: Any) -> tuple[str, str]:
    """``(source, target)`` for one edge, tolerating both attr spellings.

    Edges are modelled with ``source``/``target``; some serialised forms carry
    ``source_id``/``target_id``. Reading both is not a guess — they are the same field
    under two names, and picking one would make entry detection depend on which
    serialisation reached this function.
    """
    source = getattr(edge, "source", None) or getattr(edge, "source_id", None)
    target = getattr(edge, "target", None) or getattr(edge, "target_id", None)
    return str(source or ""), str(target or "")


def entry_instance_ids(execution_nodes: list[Any], edges: list[Any]) -> list[str]:
    """The instance ids of every execution node with no inbound edge from a sibling.

    Edges FROM a trigger node do not count as inbound: a trigger runs no Lambda and
    writes no output for a downstream node to read, which is exactly why its successors
    are the nodes that need seeding. For the same reason a node fed only by native
    control states (a ``delay`` straight after the trigger) is an entry as well: the
    control writes no output either (``domain.native_controls``).

    Args:
        execution_nodes: The graph's non-trigger nodes.
        edges: Every edge in the graph, including trigger edges.

    Returns:
        Entry instance ids, in the authored order of ``execution_nodes`` so the result
        is stable across deploys (a set would reorder between runs and churn the
        Lambda's environment for no reason).

    Raises:
        EntryNodeError: Every node has an inbound edge from a sibling, i.e. the
            execution graph is a cycle or is unreachable. Nothing could ever be seeded,
            so the deploy is refused instead of shipping a pipeline that cannot start.
    """
    execution_ids = {_instance_id(node) for node in execution_nodes if _instance_id(node)}
    if not execution_ids:
        raise EntryNodeError("pipeline has no execution nodes; there is nothing to run")

    # A native control state (delay's Wait) writes no output, so a node fed only by
    # controls with no inputs of their own reads nothing upstream: seed it too.
    controls = native_control_ids(execution_nodes) & execution_ids
    inbound: dict[str, list[str]] = {nid: [] for nid in execution_ids}
    for edge in edges or []:
        source, target = _edge_ends(edge)
        if target in execution_ids and source in execution_ids and source not in inbound[target]:
            inbound[target].append(source)
    resolved = resolve_through_controls(inbound, controls)

    entries = [
        _instance_id(node)
        for node in execution_nodes
        if _instance_id(node)
        and (not inbound[_instance_id(node)] or not resolved[_instance_id(node)])
    ]
    if not entries:
        raise EntryNodeError(
            "every execution node has an inbound edge from another execution node, so "
            "the graph has no entry point and no run of it could receive input; check "
            "for a cycle"
        )
    return entries


def _subject_requirement(definition: Any) -> str:
    """The ``consumes.subject`` declaration on a node definition, whatever its shape.

    Definitions reach this function two ways and BOTH must work:

    * As a :class:`~nodes.domain.models.NodeVersionDefinition`, where ``consumes`` is a
      Pydantic model and ``subject`` is a ``SubjectRequirement`` enum.
    * As the deploy worker's ``_NodeDefEntry`` — a plain ``dict`` subclass whose only
      attribute is ``connections``, with ``consumes`` as a KEY.

    Reading only the attribute is what shipped, and on the dict shape production
    actually passes it silently evaluated to ``None`` for every node, so the gate never
    fired once. A deploy-time guard that cannot fail is worse than none: it reads as
    coverage.
    """
    if definition is None:
        return "none"

    consumes = None
    if isinstance(definition, dict):
        consumes = definition.get("consumes")
    if consumes is None:
        consumes = getattr(definition, "consumes", None)
    if consumes is None:
        return "none"

    if isinstance(consumes, dict):
        requirement = consumes.get("subject")
    else:
        requirement = getattr(consumes, "subject", None)

    # A StrEnum stringifies to its value; a bare str passes through.
    return str(requirement or "none")


def assert_subject_satisfiable(
    entry_nodes: list[Any],
    *,
    definitions: dict[str, Any],
    trigger_can_supply_subject: bool,
) -> None:
    """Refuse a deploy whose entry nodes need a subject no trigger can supply.

    ``definitions`` maps ``node_type`` to its seeded catalog definition, whose
    ``consumes`` block says whether the node requires the run's subject asset.

    Only ``required`` counts. ``optional`` nodes have another source — ``document-proxy``
    behind ``office-to-pdf`` renders an intermediate PDF that no asset reference names —
    so demanding a subject-bearing trigger for them would refuse valid graphs.

    A pipeline that structurally cannot receive its input should fail to DEPLOY. The
    alternative — which is what shipped — is that it deploys clean and then behaves
    differently from a sibling pipeline at runtime, which is a much more expensive
    place to discover the same fact.
    """
    demanding: list[str] = []
    for node in entry_nodes:
        definition = definitions.get(str(getattr(node, "node_type", "")))
        if _subject_requirement(definition) == "required":
            demanding.append(f"{getattr(node, 'node_type', '?')} ({_instance_id(node)})")

    if demanding and not trigger_can_supply_subject:
        raise EntryNodeError(
            "these entry nodes require a subject asset but no trigger on this graph can "
            f"supply one: {', '.join(demanding)}. Add a trigger that carries an asset, "
            "or relax the nodes' consumes.subject declaration"
        )
