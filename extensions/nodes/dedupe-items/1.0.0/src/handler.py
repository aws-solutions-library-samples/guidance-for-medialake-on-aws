"""Dedupe Items — one entry per identity in a list, with a map back to the input.

Generic list deduplication for any pipeline: entity mentions before they are resolved,
search hits from several sources, tags from several models.

## How an item's key is chosen

``keys`` is an ordered list of field paths. The FIRST one with a non-empty value is the
item's key, and the key remembers which field it came from: an item keyed on
``externalId`` never collides with one keyed on ``name``, because a stable id and a
spelling are different kinds of evidence. Values are compared in the form ``normalise``
selects, using the same normalisation as the entity nodes
(``medialake_node_core.entity_identity``), so this node and ``create-entity`` agree on
what "the same name" means. ``groupBy`` scopes keys (for example by type, so a topic
"Apple" and an organisation "Apple" stay two entries).

An item with no key value in any field is kept as its own entry and counted in
``unkeyed``; dropping it would lose data silently.

## Why it writes nothing

``write_scope: read_only`` and ``map_compatible: true``: the node only reshapes its
input, so it is safe anywhere, including as a ``map-items`` processor, and a run with
the same input gives the same output (``deterministic: true``).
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

from medialake_node_core.entity_identity import normalise_name  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["MAX_ITEMS", "MERGE_RULES", "NORMALISE_MODES", "dedupe", "handler"]

#: Largest list accepted. Bounds memory; a bigger list should be chunked by map-items.
MAX_ITEMS = 50_000

MERGE_RULES = ("first", "last", "longest", "union", "max", "min")
NORMALISE_MODES = ("none", "basic", "names")

_MISSING = object()


def _get(item: Any, path: str) -> Any:
    """A dot-path value; ``_MISSING`` when any segment is absent."""
    current = item
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.lstrip("-").isdigit():
            index = int(part)
            if -len(current) <= index < len(current):
                current = current[index]
            else:
                return _MISSING
        else:
            return _MISSING
    return current


def _set(item: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    current = item
    for part in parts[:-1]:
        nxt = current.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            current[part] = nxt
        current = nxt
    current[parts[-1]] = value


def _key_form(value: Any, mode: str) -> str:
    """The comparison form of one key value; empty means "no value"."""
    if value is _MISSING or value is None:
        return ""
    # Non-strings carry a type marker so the number 1 never matches the string "1".
    if isinstance(value, bool | int | float):
        return f"#{type(value).__name__}:{json.dumps(value)}"
    if isinstance(value, dict | list):
        if not value:
            return ""
        return "#json:" + json.dumps(value, sort_keys=True, separators=(",", ":"))
    text = str(value)
    if mode == "none":
        return text.strip()
    if mode == "names":
        return normalise_name(text, strip_titles=True, strip_legal_suffixes=True)
    return normalise_name(text)


def _distinct(values: list[Any], mode: str) -> list[Any]:
    seen: set[str] = set()
    out: list[Any] = []
    for value in values:
        form = _key_form(value, mode) or json.dumps(value, sort_keys=True, default=str)
        if form not in seen:
            seen.add(form)
            out.append(value)
    return out


def _merge_values(rule: str, values: list[Any], mode: str) -> Any:
    """Combine one field across a group's items (in input order)."""
    present = [v for v in values if v is not _MISSING and v is not None and v != ""]
    if not present:
        return _MISSING
    if rule == "first":
        return present[0]
    if rule == "last":
        return present[-1]
    if rule == "longest":
        return max(present, key=lambda v: len(v) if hasattr(v, "__len__") else 0)
    if rule == "union":
        flat: list[Any] = []
        for value in present:
            flat.extend(value if isinstance(value, list) else [value])
        return _distinct(flat, mode)
    numbers = [v for v in present if isinstance(v, int | float) and not isinstance(v, bool)]
    if not numbers:
        return present[0]
    return max(numbers) if rule == "max" else min(numbers)


def _settings(config: dict[str, Any]) -> dict[str, Any]:
    keys = config.get("keys")
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.split(",")]
    keys = [str(k).strip() for k in (keys or []) if str(k).strip()]
    if not keys:
        raise NodeContractError("dedupe-items: keys must name at least one field")

    mode = str(config.get("normalise") or "basic")
    if mode not in NORMALISE_MODES:
        raise NodeContractError(f"dedupe-items: normalise must be one of {NORMALISE_MODES}")

    merge = config.get("merge") or {}
    if isinstance(merge, str):
        try:
            merge = json.loads(merge) if merge.strip() else {}
        except json.JSONDecodeError as exc:
            raise NodeContractError(f"dedupe-items: merge is not valid JSON: {exc}") from exc
    if not isinstance(merge, dict):
        raise NodeContractError("dedupe-items: merge must be an object of field -> rule")
    for field_path, rule in merge.items():
        if rule not in MERGE_RULES:
            raise NodeContractError(
                f"dedupe-items: merge rule {rule!r} for {field_path!r} is not one of {MERGE_RULES}"
            )

    return {
        "items_path": str(
            config.get("itemsPath") if config.get("itemsPath") is not None else "items"
        ),
        "keys": keys,
        "mode": mode,
        "group_by": str(config.get("groupBy") or "").strip(),
        "merge": {str(k): str(v) for k, v in merge.items()},
        "keep_sources": bool(config.get("keepSources", True)),
        "sources_field": str(config.get("sourcesField") or "_sources"),
    }


def dedupe(items: list[Any], s: dict[str, Any]) -> dict[str, Any]:
    """Deduplicate *items* under settings *s* (see :func:`_settings`). Pure."""
    groups: dict[tuple[str, str, str], list[int]] = {}
    order: list[tuple[str, str, str]] = []
    unkeyed = 0
    for i, item in enumerate(items):
        group = _key_form(_get(item, s["group_by"]), s["mode"]) if s["group_by"] else ""
        key: tuple[str, str, str] | None = None
        for field_path in s["keys"]:
            form = _key_form(_get(item, field_path), s["mode"])
            if form:
                key = (group, field_path, form)
                break
        if key is None:
            unkeyed += 1
            key = (group, "", f"#unkeyed:{i}")
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(i)

    out_items: list[Any] = []
    index: list[int] = [0] * len(items)
    for position, key in enumerate(order):
        members = groups[key]
        first = items[members[0]]
        if isinstance(first, dict):
            merged = json.loads(json.dumps(first, default=str))
            for field_path, rule in s["merge"].items():
                value = _merge_values(
                    rule, [_get(items[m], field_path) for m in members], s["mode"]
                )
                if value is not _MISSING:
                    _set(merged, field_path, value)
            if s["keep_sources"]:
                merged[s["sources_field"]] = list(members)
        else:
            merged = first
        out_items.append(merged)
        for member in members:
            index[member] = position

    return {
        "items": out_items,
        "index": index,
        "counts": {
            "input": len(items),
            "output": len(out_items),
            "duplicates": len(items) - len(out_items),
            "unkeyed": unkeyed,
        },
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Deduplicate the list at ``itemsPath`` in the primary input."""
    s = _settings(dict(ctx.config or {}))
    data: Any = inputs.data or {}
    items = _get(data, s["items_path"]) if s["items_path"] else data
    if items is _MISSING:
        raise NodeContractError(f"dedupe-items: no list at itemsPath {s['items_path']!r}")
    if not isinstance(items, list):
        raise NodeContractError(
            f"dedupe-items: itemsPath {s['items_path']!r} holds a "
            f"{type(items).__name__}, not a list"
        )
    if len(items) > MAX_ITEMS:
        raise NodeContractError(
            f"dedupe-items: {len(items)} items is more than {MAX_ITEMS}; split the list "
            "with map-items first"
        )
    result = dedupe(items, s)
    ctx.logger.info("dedupe-items", extra=result["counts"])
    return NodeOutput(status="success", data=result)
