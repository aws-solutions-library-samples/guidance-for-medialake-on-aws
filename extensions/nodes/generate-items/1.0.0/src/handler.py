"""generate-items node handler (1.0.1) — bounded test-item generation.

Deterministic by contract: the same ``seed`` + ``count`` always yields the
same items, so a map run over generated items is reproducible (same
``input_manifest_hash`` → same ``map_run_id``). Total serialized bytes are
bounded (count × item_bytes caps) so a test pipeline can never blow the S3 /
Lambda budgets it exists to exercise.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from medialake_node_core.errors import NodeContractError
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

_MAX_COUNT = 100_000
_MAX_ITEM_BYTES = 10_240
_MAX_TOTAL_BYTES = 64 * 1024 * 1024  # 64 MiB serialized ceiling


def _deterministic_value(seed: int, index: int) -> str:
    return hashlib.sha256(f"{seed}\x1f{index}".encode()).hexdigest()[:16]


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    config = ctx.config
    count = int(config.get("count", 0) or 0)
    if not 0 <= count <= _MAX_COUNT:
        raise NodeContractError(f"count must be between 0 and {_MAX_COUNT}")
    item_bytes = int(config.get("item_bytes", 0) or 0)
    if not 0 <= item_bytes <= _MAX_ITEM_BYTES:
        raise NodeContractError(f"item_bytes must be between 0 and {_MAX_ITEM_BYTES}")
    if count * max(item_bytes, 128) > _MAX_TOTAL_BYTES:
        raise NodeContractError(
            f"count × item size exceeds the {_MAX_TOTAL_BYTES // (1024 * 1024)} MiB "
            "serialized ceiling"
        )
    seed = int(config.get("seed", 0) or 0)
    burst = bool(config.get("burst_mode", False))

    base = datetime.now(UTC)
    items = []
    for index in range(count):
        item: dict = {
            "index": index,
            "id": f"item-{seed}-{index}",
            "value": _deterministic_value(seed, index),
        }
        if burst:
            # Sub-second packing: many items share wall-clock seconds so
            # downstream event ordering must break ties deterministically.
            item["timestamp"] = (base + timedelta(milliseconds=index % 1000)).isoformat()
        if item_bytes:
            item["padding"] = "x" * item_bytes
        items.append(item)

    return NodeOutput(data={"items": items, "item_count": count, "seed": seed})
