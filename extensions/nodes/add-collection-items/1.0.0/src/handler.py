"""add-collection-items 1.0.0: add assets, segments or entities to a collection."""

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
    resolve_items,
    to_ref,
)
from medialake_node_core.errors import NodePermanentError  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]


def _subject(ctx: NodeContext) -> str | None:
    """The run's one subject asset, when it has exactly one (the default for a bare range)."""
    subjects = list(getattr(ctx, "subject_asset_ids", None) or [])
    return subjects[0] if len(subjects) == 1 else None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    collection_id = resolve_collection_id(config, inputs.data)
    default_asset = _subject(ctx)
    refs: list[dict[str, Any]] = []
    for entry in resolve_items(config, inputs.data):
        ref = to_ref(entry, default_asset_id=default_asset)
        if ref not in refs:
            refs.append(ref)
    outcome = CollectionsClient(ctx.http).add_items(collection_id, refs)
    failed = [r for r in outcome["results"] if r.get("status") == "failed"]
    if failed and config.get("failOnItemErrors", True):
        first = (failed[0].get("error") or {}).get("message") or failed[0].get("status")
        raise NodePermanentError(
            f"{len(failed)} of {len(refs)} items could not be added to collection "
            f"{collection_id}: {first}"
        )
    return NodeOutput(data={"collection_id": collection_id, "refs": refs, **outcome})
