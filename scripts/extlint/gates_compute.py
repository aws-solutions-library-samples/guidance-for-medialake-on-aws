"""G27 — compute: the node says what it runs on, in that compute's own words.

The strict model refuses the old sizing keys and a ``compute.type`` that disagrees with
``execution_pattern``, and each type's model refuses another type's keys and most bounds. What
this gate adds is the shape every version must have, with the finding named by file:

- a version whose pattern runs node code declares ``compute``; one that runs none declares none;
- ``compute.type`` agrees with ``execution_pattern``;
- the block parses under its type (keys and bounds, the Fargate ``(vcpu, memory)`` pairs);
- a Lambda runs at most 900 seconds, the service's own limit.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import common
from .common import GateResult, load_json
from .gates_release import Context

LAMBDA_MAX_TIMEOUT_S = 900


def check_compute(manifest: Mapping[str, Any]) -> list[str]:
    common.ensure_shared_utilities_on_path()
    from shared_utilities import compute_sizing  # noqa: PLC0415

    pattern = str(manifest.get("execution_pattern", ""))
    expected = compute_sizing.compute_type_for_pattern(pattern)
    compute = manifest.get("compute")
    if expected is None:
        return (
            [f"compute: {pattern!r} runs no node code; declare no compute"]
            if compute is not None
            else []
        )
    if compute is None:
        return [f"compute: required for execution_pattern {pattern!r} (type {expected!r})"]
    if not isinstance(compute, Mapping) or compute.get("type") != expected:
        got = compute.get("type") if isinstance(compute, Mapping) else compute
        return [
            f"compute.type: {got!r} does not run execution_pattern {pattern!r}; use {expected!r}"
        ]
    try:
        parsed = compute_sizing.parse_compute(compute)
    except ValueError as exc:
        return [f"compute: {' '.join(str(exc).split())}"]
    if expected == "lambda" and (parsed.timeout_seconds or 0) > LAMBDA_MAX_TIMEOUT_S:
        return [
            f"compute.timeout_seconds: {parsed.timeout_seconds} exceeds Lambda's {LAMBDA_MAX_TIMEOUT_S} s"
        ]
    return []


def gate_g27_compute(ctx: Context) -> GateResult:
    result = GateResult(
        "G27", "compute declared in the words of the pattern's compute type, within its bounds"
    )
    for version in ctx.versions:
        if version.family != "node" or not version.manifest.is_file():
            continue
        try:
            data = load_json(version.manifest)
        except ValueError:
            continue  # G1 reports unreadable files
        if not isinstance(data, dict):
            continue
        result.checked += 1
        for problem in check_compute(data):
            result.add(version.manifest, problem)
    return result
