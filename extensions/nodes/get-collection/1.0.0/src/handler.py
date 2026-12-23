"""get-collection 1.0.0: read one collection through the Collections API."""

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


def collection_fields(collection: dict[str, Any]) -> dict[str, Any]:
    """The fields later nodes address most, lifted out of the collection."""
    return {
        "collection": collection,
        "collection_id": collection.get("id", ""),
        "name": collection.get("name", ""),
        "version": collection.get("version"),
        "metadata": collection.get("metadata") or {},
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    collection_id = resolve_collection_id(ctx.config, inputs.data)
    return NodeOutput(data=collection_fields(CollectionsClient(ctx.http).get(collection_id)))
