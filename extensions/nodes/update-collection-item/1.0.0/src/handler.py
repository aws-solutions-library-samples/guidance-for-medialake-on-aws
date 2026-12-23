"""update-collection-item 1.0.0: move an item, or give a segment item a new range."""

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
    ref_key_of,
    resolve_collection_id,
    to_ref,
    walk,
)
from medialake_node_core.errors import NodeContractError  # noqa: E402
from medialake_node_core.refs import parse_ref  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _item(config: dict[str, Any], data: Any) -> Any:
    item = config.get("item")
    if item in (None, "", {}):
        path = _text(config.get("itemSourcePath"))
        item = walk(data, path) if path else None
    if item in (None, "", {}):
        raise NodeContractError("No item: set 'item' or an 'itemSourcePath' that resolves.")
    return item


def _new_range(config: dict[str, Any], item: Any) -> dict[str, Any]:
    """The segment ref with the same asset as ``item`` and the configured start and end."""
    start, end = config.get("startSeconds"), config.get("endSeconds")
    if start in (None, "") or end in (None, ""):
        raise NodeContractError("Set Range needs both 'startSeconds' and 'endSeconds'.")
    key = ref_key_of(item)
    if not key.startswith("ASEG#"):
        raise NodeContractError("Only a segment item has a range to set.")
    asset_id = key.split("#", 2)[1]
    ref = to_ref({"assetId": asset_id, "start": float(start), "end": float(end)})
    parse_ref(ref)
    return ref


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    collection_id = resolve_collection_id(config, inputs.data)
    item = _item(config, inputs.data)
    key = ref_key_of(item)
    action = str(config.get("action") or "move")
    client = CollectionsClient(ctx.http)
    if action == "move":
        after, before = _text(config.get("after")), _text(config.get("before"))
        if not after and not before:
            raise NodeContractError("Move needs 'after', 'before' or both.")
        result = client.move_item(
            collection_id,
            key,
            after=ref_key_of(after) if after else None,
            before=ref_key_of(before) if before else None,
        )
        new_key = key
    elif action == "set_range":
        ref = _new_range(config, item)
        result = client.replace_item_range(collection_id, key, ref)
        from medialake_node_core.refs import ref_key as _ref_key

        new_key = _ref_key(parse_ref(ref))
    else:
        raise NodeContractError(f"action must be move or set_range, not {action!r}")
    return NodeOutput(
        data={
            "collection_id": collection_id,
            "action": action,
            "ref_key": new_key,
            "result": result,
        }
    )
