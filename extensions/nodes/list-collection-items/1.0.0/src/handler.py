"""list-collection-items 1.0.0: a collection's assets, segments and entities, in order."""

from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core.collections_client import (  # noqa: E402
    CollectionsClient,
    resolve_collection_id,
)
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]


def _kinds(value: Any) -> set[str]:
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",")]
    return {str(v) for v in (value or []) if str(v)}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    collection_id = resolve_collection_id(config, inputs.data)
    limit = int(config.get("maxItems") or 1000)
    kinds = _kinds(config.get("kinds"))
    rows, truncated = CollectionsClient(ctx.http).all_items(
        collection_id, max_items=limit, excluded=bool(config.get("includeExcluded"))
    )
    if kinds:
        rows = [r for r in rows if r.get("kind") in kinds]
    asset_ids: list[str] = []
    for row in rows:
        asset_id = (row.get("ref") or {}).get("assetId")
        if asset_id and asset_id not in asset_ids:
            asset_ids.append(asset_id)
    return NodeOutput(
        data={
            "collection_id": collection_id,
            "items": rows,
            "refs": [r["ref"] for r in rows if isinstance(r.get("ref"), dict)],
            "asset_ids": asset_ids,
            "count": len(rows),
            "truncated": truncated,
        }
    )
