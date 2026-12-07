"""Cross-pipeline trigger cycle detection — pure Python, no AWS imports.

Detects circular dependencies in cross-pipeline trigger chains using
depth-first search with path tracking.  Prevents infinite execution
loops where pipeline A triggers B which triggers A (or longer chains).
"""

from __future__ import annotations


def detect_trigger_cycles(
    pipeline_id: str,
    source_pipeline_ids: list[str],
    all_pipeline_triggers: dict[str, list[str]],
) -> list[str] | None:
    """DFS cycle detection across pipeline trigger chains.

    Builds a dependency graph that includes the pipeline being deployed,
    then runs depth-first search from that pipeline to detect cycles.

    Args:
        pipeline_id: The pipeline being deployed.
        source_pipeline_ids: Pipelines this pipeline listens to
            (extracted from pipeline-event-trigger nodes).
        all_pipeline_triggers: Existing cross-pipeline dependency graph
            mapping ``pipeline_id → list[source_pipeline_ids]``.
            **Not modified** — a shallow copy is made internally.

    Returns:
        A list representing the cycle path if a cycle is found
        (e.g. ``['A', 'B', 'C', 'A']``), or ``None`` if no cycle exists.

    Invariants:
        - ``visited`` set only grows (nodes are never removed).
        - ``path`` list maintains the current DFS exploration path.
        - Every node in ``path`` is also in ``visited``.
    """

    # Build graph including the pipeline being deployed.
    # Shallow-copy so we never mutate the caller's data.
    graph: dict[str, list[str]] = {k: list(v) for k, v in all_pipeline_triggers.items()}
    graph[pipeline_id] = list(source_pipeline_ids)

    visited: set[str] = set()
    path: list[str] = []

    def _dfs(current: str) -> list[str] | None:
        # Cycle detected: current is already in the active path.
        if current in path:
            cycle_start = path.index(current)
            return path[cycle_start:] + [current]

        # Already fully explored from a previous branch — no cycle here.
        if current in visited:
            return None

        visited.add(current)
        path.append(current)

        for dependency in graph.get(current, []):
            cycle = _dfs(dependency)
            if cycle is not None:
                return cycle

        path.pop()
        return None

    return _dfs(pipeline_id)
