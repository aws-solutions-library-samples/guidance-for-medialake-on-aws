"""update-collection 1.0.0: change a collection's name, description or metadata."""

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
from medialake_node_core.errors import NodeContractError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _keys(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [k.strip() for k in value.split(",") if k.strip()]
    if not isinstance(value, list):
        raise NodeContractError("'removeMetadataKeys' must be a list of field names.")
    return [str(k).strip() for k in value if str(k).strip()]


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    collection_id = resolve_collection_id(config, inputs.data)
    metadata = config.get("metadata")
    if metadata in ("", None):
        metadata = None
    elif not isinstance(metadata, dict):
        raise NodeContractError("'metadata' must be a JSON object.")
    removals = _keys(config.get("removeMetadataKeys"))
    name, description = _text(config.get("name")), _text(config.get("description"))
    if name is None and description is None and metadata is None and not removals:
        raise NodeContractError(
            "Nothing to update: set 'name', 'description', 'metadata' or 'removeMetadataKeys'."
        )
    expected = config.get("expectedVersion")
    collection = CollectionsClient(ctx.http).update(
        collection_id,
        name=name,
        description=description,
        metadata=metadata,
        metadata_mode=str(config.get("metadataMode") or "merge"),
        remove_metadata_keys=removals,
        expected_version=int(expected) if expected not in (None, "") else None,
    )
    return NodeOutput(
        data={
            "collection": collection,
            "collection_id": collection.get("id", collection_id),
            "name": collection.get("name", ""),
            "version": collection.get("version"),
            "metadata": collection.get("metadata") or {},
        }
    )
