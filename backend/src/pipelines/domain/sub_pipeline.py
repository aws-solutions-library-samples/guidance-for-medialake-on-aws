"""Sub-pipeline domain models and validation.

A pipeline step can invoke another managed pipeline as a child execution:
- Child carries parent lineage (SPAWNED edge, parentNodeRunId)
- Failures propagate (child failure = step failure with drill-through)
- Aborts cascade (parent abort → child abort)
- Composition cycles are rejected at validation

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SubPipelineConfig:
    """Configuration for an invoke-pipeline node."""

    target_pipeline_id: str
    target_environment: str = "production"
    input_mapping: dict[str, str] = field(default_factory=dict)
    timeout_seconds: int = 900
    propagate_abort: bool = True


@dataclass
class SubPipelineInvocation:
    """Record of a sub-pipeline invocation for lineage."""

    parent_execution_id: str
    parent_node_run_id: str
    parent_pipeline_id: str
    child_execution_id: str
    child_pipeline_id: str
    status: str = "pending"


def detect_composition_cycles(
    pipeline_id: str,
    target_pipeline_id: str,
    get_pipeline_targets: Any = None,
    max_depth: int = 10,
) -> list[str] | None:
    """Detect if invoking target_pipeline_id would create a cycle.

    Performs a BFS from target_pipeline_id looking for pipeline_id
    in its own sub-pipeline references. Returns the cycle path if
    found, None if safe.

    Args:
        pipeline_id: The pipeline containing the invoke-pipeline node.
        target_pipeline_id: The pipeline being invoked as a sub-pipeline.
        get_pipeline_targets: Callable(pipeline_id) → list[target_ids]
            that resolves which pipelines a given pipeline invokes.
        max_depth: Maximum traversal depth (prevents infinite loops on
            uncached/broken data).

    Returns:
        List of pipeline IDs forming the cycle path, or None if no cycle.
    """
    if pipeline_id == target_pipeline_id:
        return [pipeline_id, target_pipeline_id]

    if get_pipeline_targets is None:
        return None

    visited: set[str] = {pipeline_id}
    queue: list[tuple[str, list[str]]] = [(target_pipeline_id, [pipeline_id, target_pipeline_id])]

    depth = 0
    while queue and depth < max_depth:
        depth += 1
        next_queue: list[tuple[str, list[str]]] = []
        for current, path in queue:
            if current in visited:
                continue
            visited.add(current)
            try:
                targets = get_pipeline_targets(current)
            except Exception:
                continue
            for t in targets:
                if t == pipeline_id:
                    return [*path, t]
                if t not in visited:
                    next_queue.append((t, [*path, t]))
        queue = next_queue

    return None
