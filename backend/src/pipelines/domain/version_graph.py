"""The as-ran graph of a pipeline version, from its version records.

Not every ``PIPELINE#…#VERSION#n`` record holds a graph. A deploy writes
``{"configuration": …, "compiler_manifest": …}``; automatic node-patch adoption
and its reverts write an AUDIT record — which node type moved, from and to,
and (for adoptions) each node's pinned version — with no edges at all.

Readers used to take ``parsed.get("configuration") or parsed``: for an audit
record that handed the canvas the audit dict AS the graph — 18 nodes, 0 edges —
and replay drew the nodes as one unconnected column (found live on a
Default-Video-Pipeline run at such a version).

Adoption only ever changes node VERSION pins, never the graph's shape. So the
graph of an audit version is the nearest earlier version that has one, with
the pins the audit record lists applied on top.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

#: Fetches one version record (``{"snapshot": str | dict, …}``) or ``None``.
GetVersion = Callable[[int], dict[str, Any] | None]


def _parse(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if not record:
        return None
    raw = record.get("snapshot")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def graph_of(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """The graph in a parsed version snapshot, or ``None`` when it has none.

    A graph has a ``nodes`` list and an ``edges`` list. Accepts the deploy shape
    (``{"configuration": {...}}``) and a bare configuration.
    """
    if not snapshot:
        return None
    candidate = snapshot.get("configuration")
    if not isinstance(candidate, dict):
        candidate = snapshot
    if isinstance(candidate.get("nodes"), list) and isinstance(candidate.get("edges"), list):
        return candidate
    return None


def _pins(snapshot: dict[str, Any]) -> dict[str, str]:
    """instance id → pinned version, from an audit record.

    An adoption lists every node's pin under ``nodes``. A revert has no ``nodes``;
    its ``instances`` went back to ``to``.
    """
    out: dict[str, str] = {}
    if not snapshot.get("nodes") and snapshot.get("to"):
        return {str(i): str(snapshot["to"]) for i in snapshot.get("instances") or []}
    for n in snapshot.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        iid = n.get("instance_id") or n.get("instanceId")
        ver = n.get("version")
        if iid and ver:
            out[str(iid)] = str(ver)
    return out


def _with_pins(graph: dict[str, Any], pins: dict[str, str]) -> dict[str, Any]:
    if not pins:
        return graph
    nodes = []
    for n in graph.get("nodes") or []:
        iid = n.get("instance_id") or n.get("instanceId") if isinstance(n, dict) else None
        nodes.append({**n, "version": pins[iid]} if iid in pins else n)
    return {**graph, "nodes": nodes}


def resolve_version_graph(
    get_version: GetVersion, version: int, *, max_lookback: int = 50
) -> dict[str, Any] | None:
    """The graph version ``version`` ran, or ``None`` when no record yields one.

    A version with its own graph returns it. An audit version walks back to the
    nearest earlier version that has a graph and applies each audit record's pins
    on the way forward, oldest first, so the result carries the versions pinned
    at ``version``.
    """
    pending: list[dict[str, str]] = []
    for v in range(version, max(0, version - max_lookback), -1):
        snapshot = _parse(get_version(v))
        graph = graph_of(snapshot)
        if graph is not None:
            for pins in reversed(pending):
                graph = _with_pins(graph, pins)
            return graph
        if snapshot is not None:
            pending.append(_pins(snapshot))
    return None


class NoGraphToRestore(ValueError):
    """The version's records hold no pipeline graph, so there is nothing to restore."""


def configuration_to_restore(get_version: GetVersion, version: int) -> dict[str, Any]:
    """The full configuration version ``version`` held, to write back on a restore.

    The graph it ran (``resolve_version_graph``, so an audit version gets its pins on
    the nearest earlier graph) plus the version's own settings and variables when the
    record carries them.

    Raises:
        NoGraphToRestore: No record at or before ``version`` holds a graph.
    """
    graph = resolve_version_graph(get_version, version)
    if graph is None:
        raise NoGraphToRestore(f"version {version} holds no pipeline graph to restore")
    return dict(graph)
