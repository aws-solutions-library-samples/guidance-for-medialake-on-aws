"""List operations — pure functions over a list of items. No AWS, no I/O.

One function per operation the node offers: filter, sort, limit, dedupe,
flatten and group. Each takes the item list and the node's config and returns
a new list; none mutates its input.

Filtering uses the same operators, path syntax and coercion as the
conditional-branch node (``_resolve_path``, ``_coerce``, ``_apply_operator`` are
copies of that node's 1.0.0 code), so "keep the items a branch rule would match"
means the same thing in both. ``tests/test_ops.py`` asserts the copies stay
identical in behaviour.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from typing import Any

__all__ = [
    "OPERATIONS",
    "ListOpsError",
    "dedupe",
    "filter_items",
    "flatten",
    "group",
    "limit",
    "resolve_path",
    "sort_items",
]

_REGEX_MAX_INPUT_LEN: int = 10_000


class ListOpsError(ValueError):
    """The configuration cannot be applied (raised as a contract error by the handler)."""


# ---------------------------------------------------------------------------
# Shared with conditional-branch 1.0.0 (kept identical; see module docstring)
# ---------------------------------------------------------------------------


def resolve_path(data: Any, path: str) -> Any:
    """Walk ``path`` on ``data``; ``None`` if missing. Numeric segments index lists."""
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list):
            try:
                idx = int(segment)
            except (ValueError, TypeError):
                return None
            if -len(current) <= idx < len(current):
                current = current[idx]
            else:
                return None
        else:
            return None
    return current


def _coerce(value: Any, value_type: str | None) -> Any:
    if value_type == "number":
        return float(value)
    if value_type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            s = value.strip().lower()
            if s == "true":
                return True
            if s == "false":
                return False
            raise ValueError(f"Cannot coerce {value!r} to boolean")
        return bool(value)
    if value_type == "string":
        return str(value)
    return value


def _apply_operator(
    field_value: Any, operator: str, rule_value: Any, value_type: str | None
) -> bool:
    if operator == "exists":
        return field_value is not None
    if operator == "notExists":
        return field_value is None
    if operator == "regex":
        s = str(field_value)
        if len(s) > _REGEX_MAX_INPUT_LEN:
            return False
        try:
            pattern = re.compile(rule_value)
        except re.error:
            return False
        return bool(pattern.search(s))
    if operator == "contains":
        if isinstance(field_value, str):
            return str(rule_value) in field_value
        if isinstance(field_value, list):
            return rule_value in field_value
        return False
    if operator == "startsWith":
        return str(field_value).startswith(str(rule_value))
    if operator == "endsWith":
        return str(field_value).endswith(str(rule_value))
    if operator == "in":
        if not isinstance(rule_value, list):
            return False
        return _coerce(field_value, value_type) in rule_value
    coerced_field = _coerce(field_value, value_type)
    coerced_rule = _coerce(rule_value, value_type)
    if operator == "eq":
        return coerced_field == coerced_rule
    if operator == "ne":
        return coerced_field != coerced_rule
    f_float = float(coerced_field)  # type: ignore[arg-type]
    r_float = float(coerced_rule)  # type: ignore[arg-type]
    if operator == "gt":
        return f_float > r_float
    if operator == "gte":
        return f_float >= r_float
    if operator == "lt":
        return f_float < r_float
    if operator == "lte":
        return f_float <= r_float
    return False


OPERATORS = frozenset(
    {
        "eq", "ne", "gt", "gte", "lt", "lte", "exists", "notExists",
        "contains", "startsWith", "endsWith", "in", "regex",
    }
)  # fmt: skip


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


def _path(config: dict[str, Any], key: str, *, required: bool = True) -> str:
    value = str(config.get(key) or "").strip()
    if required and not value:
        raise ListOpsError(f"'{key}' is required for this operation")
    return value


def _value_at(item: Any, path: str) -> Any:
    """``item`` itself for an empty path, else the value at ``path``."""
    return item if not path else resolve_path(item, path)


def filter_items(items: list[Any], config: dict[str, Any]) -> list[Any]:
    """Keep the items that match the conditions (``match``: ``all`` or ``any``)."""
    conditions = config.get("conditions")
    if not isinstance(conditions, list) or not conditions:
        raise ListOpsError("'conditions' must be a non-empty list of {field, operator, value}")
    for c in conditions:
        if not isinstance(c, dict) or c.get("operator") not in OPERATORS:
            raise ListOpsError(
                f"each condition needs an operator, one of {sorted(OPERATORS)}; got {c!r}"
            )
    combine = all if str(config.get("match") or "all") == "all" else any

    def matches(item: Any) -> bool:
        def one(c: dict[str, Any]) -> bool:
            try:
                return _apply_operator(
                    _value_at(item, str(c.get("field") or "")),
                    c["operator"],
                    c.get("value"),
                    c.get("value_type"),
                )
            except (ValueError, TypeError):
                return False  # an uncomparable value is a non-match, as in a branch rule

        return combine(one(c) for c in conditions)

    return [item for item in items if matches(item)]


def _sort_key(value: Any) -> tuple[int, Any]:
    """Order numbers, then strings, then booleans, then other JSON; missing last."""
    if value is None:
        return (4, "")
    if isinstance(value, bool):
        return (2, value)
    if isinstance(value, (int, float)):
        return (0, value)
    if isinstance(value, str):
        return (1, value)
    return (3, json.dumps(value, sort_keys=True))


def sort_items(items: list[Any], config: dict[str, Any]) -> list[Any]:
    """Stable sort by ``sortKey`` (empty = the item itself).

    Numbers sort before strings, then booleans, then other JSON; items whose key
    is missing go last in either direction. Equal keys keep their input order.
    """
    key = _path(config, "sortKey", required=False)
    descending = bool(config.get("descending", False))
    buckets: dict[int, list[Any]] = {}
    missing: list[Any] = []
    for item in items:
        value = _value_at(item, key)
        if value is None:
            missing.append(item)
        else:
            buckets.setdefault(_sort_key(value)[0], []).append(item)
    ordered = [
        item
        for bucket in sorted(buckets)
        for item in sorted(
            buckets[bucket],
            key=lambda i: _sort_key(_value_at(i, key))[1],
            reverse=descending,  # Python keeps equal items in input order either way
        )
    ]
    return ordered + missing


def limit(items: list[Any], config: dict[str, Any]) -> list[Any]:
    """``count`` items starting at ``offset`` (negative offset counts from the end)."""
    try:
        offset = int(config.get("offset") or 0)
        count = config.get("count")
        count = None if count in (None, "") else int(count)
    except (TypeError, ValueError) as exc:
        raise ListOpsError("'offset' and 'count' must be integers") from exc
    if count is not None and count < 0:
        raise ListOpsError("'count' must not be negative")
    start = offset if offset >= 0 else max(len(items) + offset, 0)
    return items[start:] if count is None else items[start : start + count]


def dedupe(items: list[Any], config: dict[str, Any]) -> list[Any]:
    """Keep the first item for each value of ``dedupeKey`` (empty = the whole item)."""
    key = _path(config, "dedupeKey", required=False)
    seen: set[str] = set()
    out: list[Any] = []
    for item in items:
        marker = json.dumps(_value_at(item, key), sort_keys=True, default=str)
        if marker not in seen:
            seen.add(marker)
            out.append(item)
    return out


def flatten(items: list[Any], config: dict[str, Any]) -> list[Any]:
    """One item per child of ``childPath``; ``keepParentFields`` copies the parent's other fields.

    Child fields win on a name clash. A parent whose child list is missing or
    empty contributes nothing.
    """
    child_path = _path(config, "childPath")
    keep_parent = bool(config.get("keepParentFields", False))
    top = child_path.split(".")[0]
    out: list[Any] = []
    for parent in items:
        children = resolve_path(parent, child_path)
        if not isinstance(children, list):
            continue
        base = (
            {k: v for k, v in parent.items() if k != top}
            if keep_parent and isinstance(parent, dict)
            else {}
        )
        for child in children:
            out.append({**base, **child} if isinstance(child, dict) and base else child)
    return out


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


_AGGREGATES: dict[str, Callable[[list[Any]], Any]] = {
    "count": len,
    "sum": lambda vs: sum(n for n in map(_number, vs) if n is not None),
    "min": lambda vs: min((n for n in map(_number, vs) if n is not None), default=None),
    "max": lambda vs: max((n for n in map(_number, vs) if n is not None), default=None),
    "avg": lambda vs: (
        (sum(ns) / len(ns)) if (ns := [n for n in map(_number, vs) if n is not None]) else None
    ),
    "first": lambda vs: next((v for v in vs if v is not None), None),
    "last": lambda vs: next((v for v in reversed(vs) if v is not None), None),
    "collect": lambda vs: [v for v in vs if v is not None],
}


def group(items: list[Any], config: dict[str, Any]) -> list[Any]:
    """One item per value of ``groupKey``, in first-seen order, with the aggregates asked for.

    ``aggregates`` is a list of ``{op, field, as}``; ``op`` is one of
    count/sum/min/max/avg/first/last/collect. ``count`` needs no field. With no
    ``groupKey`` every item is one group (a summary of the whole list).
    """
    key = _path(config, "groupKey", required=False)
    aggregates = config.get("aggregates") or [{"op": "count", "as": "count"}]
    if not isinstance(aggregates, list):
        raise ListOpsError("'aggregates' must be a list of {op, field, as}")
    for a in aggregates:
        if not isinstance(a, dict) or a.get("op") not in _AGGREGATES:
            raise ListOpsError(f"each aggregate needs op, one of {sorted(_AGGREGATES)}; got {a!r}")
        if a["op"] != "count" and not str(a.get("field") or "").strip():
            raise ListOpsError(f"aggregate {a['op']!r} needs a 'field'")

    groups: dict[str, tuple[Any, list[Any]]] = {}
    for item in items:
        value = _value_at(item, key) if key else None
        marker = json.dumps(value, sort_keys=True, default=str)
        groups.setdefault(marker, (value, []))[1].append(item)

    out: list[Any] = []
    for value, members in groups.values():
        row: dict[str, Any] = {"key": value} if key else {}
        for a in aggregates:
            name = str(a.get("as") or f"{a['op']}_{a.get('field') or 'items'}")
            values = (
                members
                if a["op"] == "count"
                else [resolve_path(m, str(a["field"])) for m in members]
            )
            row[name] = _AGGREGATES[a["op"]](values)
        out.append(row)
    return out


OPERATIONS: dict[str, Callable[[list[Any], dict[str, Any]], list[Any]]] = {
    "filter": filter_items,
    "sort": sort_items,
    "limit": limit,
    "dedupe": dedupe,
    "flatten": flatten,
    "group": group,
}
