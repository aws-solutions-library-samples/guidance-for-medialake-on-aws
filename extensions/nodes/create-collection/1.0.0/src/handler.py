"""create-collection 1.0.0: create a collection through the Collections API.

The API has no idempotency key, so the node does not retry (``max_retries: 0``). With
``onExisting: reuse`` it first looks for a collection of the same name under the same
parent, which makes a rerun of a finished pipeline converge.
"""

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

from medialake_node_core.collections_client import CollectionsClient, walk  # noqa: E402
from medialake_node_core.errors import NodeContractError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]

#: Pages of a name search read when looking for an existing collection.
_SEARCH_PAGES = 3


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _name(config: dict[str, Any], data: Any) -> str:
    name = _text(config.get("name"))
    if not name:
        found = walk(data, _text(config.get("nameSourcePath")))
        name = _text(found) if isinstance(found, str) else None
    if not name:
        raise NodeContractError(
            "No name: set 'name', or a 'nameSourcePath' that resolves to a non-empty string."
        )
    return name


def _find_existing(client: CollectionsClient, name: str, parent_id: str | None) -> dict | None:
    """The collection of exactly this name directly under ``parent_id``, if the index has it."""
    cursor: str | None = None
    for _ in range(_SEARCH_PAGES):
        page = client.list(
            parent_id=parent_id, root_only=parent_id is None, search=name, limit=100, cursor=cursor
        )
        for row in page.items:
            if row.get("name") == name and (row.get("parentId") or None) == parent_id:
                return row
        cursor = page.next_cursor
        if not cursor:
            break
    return None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = inputs.data if isinstance(inputs.data, dict) else {}
    name = _name(config, data)
    parent_id = _text(config.get("parentId"))
    owner = config.get("owner") or None
    if owner is not None and (
        not isinstance(owner, dict) or not owner.get("kind") or not owner.get("id")
    ):
        raise NodeContractError("'owner' must be {kind: user | team | tenant, id}.")
    client = CollectionsClient(ctx.http)

    created = True
    collection = None
    if config.get("onExisting") == "reuse":
        collection = _find_existing(client, name, parent_id)
        created = collection is None
    if collection is None:
        collection = client.create(
            name=name,
            description=_text(config.get("description")) or "",
            parent_id=parent_id,
            type_id=_text(config.get("typeId")),
            metadata=config.get("metadata") or None,
            owner=owner,
        )
    return NodeOutput(
        data={
            "collection": collection,
            "collection_id": collection.get("id", ""),
            "name": collection.get("name", name),
            "version": collection.get("version"),
            "created": created,
        }
    )
