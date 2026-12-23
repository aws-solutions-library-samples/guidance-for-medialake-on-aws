"""delete-collection 1.0.0: soft-delete a collection."""

from __future__ import annotations

import os
import sys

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
from medialake_node_core.errors import NodePermanentError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    collection_id = resolve_collection_id(ctx.config, inputs.data)
    try:
        collection = CollectionsClient(ctx.http).delete(collection_id)
    except NodePermanentError as exc:
        # A 404 is "not there or not yours"; only a status-less NodePermanentError from the
        # client's own 404 path reaches here, and only that one is forgiven.
        if ctx.config.get("ignoreMissing") and "answered 404" in str(exc):
            return NodeOutput(
                data={"collection_id": collection_id, "deleted": False, "collection": None}
            )
        raise
    return NodeOutput(
        data={"collection_id": collection_id, "deleted": True, "collection": collection}
    )
