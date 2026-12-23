"""list-collections 1.0.0: list the collections the pipeline can read."""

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

from medialake_node_core.collections_client import CollectionsClient  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]

#: Collections one page returns at most (``GET /collections`` caps ``limit`` there).
PAGE = 100


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 - config-driven
    config = ctx.config
    limit = int(config.get("maxCollections") or 100)
    client = CollectionsClient(ctx.http)
    found: list[dict[str, Any]] = []
    cursor: str | None = None
    truncated = False
    while True:
        page = client.list(
            parent_id=_text(config.get("parentId")),
            root_only=bool(config.get("rootOnly")),
            owner_id=_text(config.get("ownerId")),
            type_id=_text(config.get("typeId")),
            search=_text(config.get("search")),
            sort=_text(config.get("sort")),
            limit=min(PAGE, limit - len(found)),
            cursor=cursor,
        )
        found.extend(page.items)
        cursor = page.next_cursor
        if not cursor or not page.items:
            break
        if len(found) >= limit:
            truncated = True
            break
    return NodeOutput(
        data={
            "collections": found,
            "collection_ids": [c.get("id", "") for c in found],
            "count": len(found),
            "truncated": truncated,
        }
    )
