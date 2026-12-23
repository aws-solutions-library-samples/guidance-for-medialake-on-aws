"""remove-collection-items 1.0.0: remove items from a collection by reference."""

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
    ref_key_of,
    resolve_collection_id,
    resolve_items,
)
from medialake_node_core.errors import NodePermanentError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]


def _subject(ctx: NodeContext) -> str | None:
    subjects = list(getattr(ctx, "subject_asset_ids", None) or [])
    return subjects[0] if len(subjects) == 1 else None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    collection_id = resolve_collection_id(config, inputs.data)
    client = CollectionsClient(ctx.http)
    if config.get("removeAll"):
        rows, truncated = client.all_items(
            collection_id, max_items=int(config.get("maxItems") or 1000)
        )
        keys = [r["refKey"] for r in rows if r.get("refKey")]
    else:
        truncated = False
        default_asset = _subject(ctx)
        keys = []
        for entry in resolve_items(config, inputs.data):
            key = ref_key_of(entry, default_asset_id=default_asset)
            if key not in keys:
                keys.append(key)
    outcome = (
        client.remove_items(collection_id, keys)
        if keys
        else {
            "results": [],
            "items": [],
            "summary": {"added": 0, "removed": 0, "skipped": 0, "failed": 0},
        }
    )
    failed = [r for r in outcome["results"] if r.get("status") == "failed"]
    if failed and config.get("failOnItemErrors", True):
        first = (failed[0].get("error") or {}).get("message") or failed[0].get("status")
        raise NodePermanentError(
            f"{len(failed)} of {len(keys)} items could not be removed from collection "
            f"{collection_id}: {first}"
        )
    return NodeOutput(
        data={
            "collection_id": collection_id,
            "ref_keys": keys,
            "truncated": truncated,
            "results": outcome["results"],
            "summary": {k: outcome["summary"][k] for k in ("removed", "skipped", "failed")},
        }
    )
