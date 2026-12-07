"""A step's sizing: its node's ``compute`` block with the step's override applied.

The node definition entry the deploy worker builds holds the node type's sizing. A step
may override it (``NodeConfig.compute``), so every site that provisions, compares or
records a step reads :func:`step_definition` instead of the entry itself. Without the
override the result is the entry unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from shared_utilities import compute_sizing


def sizing_keys(raw_compute: Any, step: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The provisioning entry's sizing keys for a ``compute`` block and an optional override.

    A Lambda gets ``memory_mb``, ``timeout_s`` and ``ephemeral_storage_mb``; a Fargate
    task ``cpu_units``, ``memory_mb``, ``ephemeral_storage_gb`` and ``timeout_s``; a Batch
    job ``vcpus``, ``memory_mb``, ``gpu_count`` and ``timeout_s``. An AgentCore node's
    Lambda is the default profile with the node's (or the step's) timeout.

    Raises:
        ValueError: The block does not parse.
    """
    node_compute = compute_sizing.parse_compute(raw_compute) if raw_compute else None
    if isinstance(node_compute, compute_sizing.AgentcoreCompute):
        node_compute = compute_sizing.LambdaCompute(timeout_seconds=node_compute.timeout_seconds)
    sizing = compute_sizing.resolve_compute(node_compute, step)
    if isinstance(sizing, compute_sizing.FargateSizing):
        return {
            "cpu_units": sizing.cpu_units,
            "memory_mb": sizing.memory_mb,
            "ephemeral_storage_gb": sizing.ephemeral_gb,
            "timeout_s": sizing.timeout_seconds,
        }
    if isinstance(sizing, compute_sizing.BatchSizing):
        return {
            "vcpus": sizing.vcpu,
            "memory_mb": sizing.memory_mb,
            "gpu_count": sizing.gpu_count,
            "timeout_s": sizing.timeout_seconds,
        }
    assert isinstance(sizing, compute_sizing.LambdaSizing)  # noqa: S101 — exhaustive
    return {
        "memory_mb": sizing.memory_mb,
        "timeout_s": sizing.timeout_seconds,
        "ephemeral_storage_mb": sizing.ephemeral_mb,
    }


def step_overrides(node: Any) -> dict[str, Any] | None:
    """The step's compute override as ``resolve_compute`` reads it, or ``None``."""
    compute = getattr(node, "compute", None)
    if compute is None:
        return None
    out = {
        key: getattr(compute, key)
        for key in ("profile", "timeout_seconds", "vcpu", "memory_mb", "gpu")
        if getattr(compute, key, None) is not None
    }
    return out or None


def step_definition(entry: Mapping[str, Any], node: Any) -> dict[str, Any]:
    """The node definition entry with this step's sizing in place of the node type's."""
    step = step_overrides(node)
    if step is None or "compute" not in entry:
        return dict(entry) if not isinstance(entry, dict) else entry
    try:
        sizing = sizing_keys(entry.get("compute"), step)
    except ValueError:
        # PIPE_037 refuses an override that does not fit its node at save; one that
        # reaches deploy anyway (the catalog changed since) keeps the node's sizing.
        return entry
    merged = type(entry)(entry) if hasattr(entry, "connections") else dict(entry)
    if hasattr(entry, "connections"):
        merged.connections = entry.connections  # type: ignore[attr-defined]
    merged.update(sizing)
    return merged
