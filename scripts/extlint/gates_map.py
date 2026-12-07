"""G18 — only Python nodes may declare themselves Map processors.

Map chunk I/O (``chunks/{index}/input.json`` in, ``output.json`` / ``failure.json``
out) exists only in the Python middleware. A node on another runtime that declares
``map_compatible: true`` would deploy as a processor, read the node's shared input
from every iteration, and overwrite the shared output — the deploy validator refuses
it (``domain.map_config.validate_processor_eligibility``); this gate refuses the
manifest before it gets that far.
"""

from __future__ import annotations

from .common import GateResult, load_json
from .gates_release import Context


def gate_g18_map_runtime(ctx: Context) -> GateResult:
    result = GateResult("G18", "map_compatible is declared only by Python nodes")
    for version in ctx.versions:
        if version.family != "node" or not version.manifest.is_file():
            continue
        result.checked += 1
        try:
            data = load_json(version.manifest)
        except ValueError:
            continue  # G1 reports unreadable files
        runtime = str(data.get("runtime") or "")
        if data.get("map_compatible") is True and not runtime.startswith("python"):
            result.add(
                version.manifest,
                f"map_compatible: true on runtime {runtime!r}; only the Python middleware "
                "implements Map chunk I/O. Set it to false (or omit it).",
            )
    return result
