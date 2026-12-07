"""List Operations — filter, sort, limit, dedupe, flatten or group a list of items.

One node for the list chores between steps: the item list comes from the primary
input at ``itemsPath`` (default ``items``) or as a whole-value ``items``
reference, the chosen operation runs (``ops.py``), and the result goes out as
``items`` — the name Map Items reads by default — with its ``count``.

An unresolved list is refused rather than treated as empty: planning around a
missing list would emit "no items" and look like success all the way down.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import ops  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = [
    "INLINE_RESULT_BYTES",
    "MAX_INPUT_BYTES",
    "MAX_INPUT_ITEMS",
    "MAX_RESULT_BYTES",
    "handler",
    "resolve_items",
]

#: Largest list accepted. Bigger lists belong in Map Items' chunked S3 manifests.
MAX_INPUT_ITEMS = 10_000
#: Largest serialized result. Above INLINE_RESULT_BYTES it is written to S3 only.
MAX_RESULT_BYTES = 16 * 1024 * 1024
#: Results up to this size are also returned inline in ``items``.
INLINE_RESULT_BYTES = 128 * 1024
#: Largest document read from ``itemsUri``.
MAX_INPUT_BYTES = 16 * 1024 * 1024


def resolve_items(config: dict[str, Any], data: dict[str, Any], s3: Any = None) -> list[Any]:
    """The item list: ``itemsUri`` (an S3 document this run wrote), else the ``items``
    reference, else ``itemsPath`` on the input.

    ``itemsUri`` names a JSON document under this execution's prefix — HTTP Request's
    ``items_uri``, or this node's own — holding a list, or ``{items: [...]}``. It is read
    with ``S3Helpers.get_run_json``, which refuses any other run's objects.
    """
    uri = str(config.get("itemsUri") or "").strip()
    if uri:
        if not uri.startswith("s3://"):
            raise NodeContractError(
                f"list-ops: itemsUri did not resolve to an s3:// URI (got {uri[:80]!r})"
            )
        try:
            document = s3.get_run_json(uri, max_bytes=MAX_INPUT_BYTES)
        except ValueError as exc:
            raise NodeContractError(f"list-ops: {exc}") from exc
        value = document.get("items") if isinstance(document, dict) else document
        where = "the itemsUri document"
    elif "items" in config and config["items"] not in (None, ""):
        value = config["items"]
        if isinstance(value, str):
            raise NodeContractError(
                f"list-ops: 'items' did not resolve to a list (got the text {value[:80]!r}); "
                "check the {{nodes.<alias>.output.<path>}} reference"
            )
        where = "the 'items' reference"
    else:
        path = str(config.get("itemsPath") or "items")
        value = ops.resolve_path(data, path)
        where = f"'{path}' in the input"
    if not isinstance(value, list):
        raise NodeContractError(
            f"list-ops: {where} is {'missing' if value is None else type(value).__name__}, "
            "not a list"
        )
    if len(value) > MAX_INPUT_ITEMS:
        raise NodeContractError(
            f"list-ops: {len(value)} items; the limit is {MAX_INPUT_ITEMS}. Use Map Items "
            "for larger lists."
        )
    return value


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Apply the configured operation and return ``{items, count}``."""
    config = dict(ctx.config or {})
    operation = str(config.get("operation") or "")
    run = ops.OPERATIONS.get(operation)
    if run is None:
        raise NodeContractError(
            f"list-ops: unknown operation {operation!r}; one of {sorted(ops.OPERATIONS)}"
        )
    items = resolve_items(config, dict(inputs.data or {}), getattr(ctx, "s3", None))
    try:
        result = run(items, config)
    except ops.ListOpsError as exc:
        raise NodeContractError(f"list-ops ({operation}): {exc}") from exc
    size = len(json.dumps(result, separators=(",", ":"), default=str).encode())
    if size > MAX_RESULT_BYTES:
        raise NodeContractError(
            f"list-ops: the result is {size} bytes; the limit is {MAX_RESULT_BYTES}. "
            "Limit or group the list first."
        )
    if size <= INLINE_RESULT_BYTES:
        return NodeOutput(data={"items": result, "items_uri": None, "count": len(result)})
    # Too big to travel inline: the whole list goes to this node's S3 artifact, and
    # the next step reads it there (``itemsUri``), like every step-to-step hand-off.
    uri = ctx.s3.node_artifact_uri(ctx.instance_id, "items.json")
    ctx.s3.put_json(uri, {"items": result, "count": len(result)})
    return NodeOutput(data={"items": None, "items_uri": uri, "count": len(result)})
