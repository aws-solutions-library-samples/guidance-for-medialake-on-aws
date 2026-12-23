"""Shared request-parsing helpers for the section read routes.

Pure request-surface parsing ONLY — this module deliberately imports no
infra surface at all (part of the Neptune-never structural guarantee:
the section routes' only infra imports are the entity repository existence
read and the OpenSearch section gateway; this module contributes none).

Validation is typed-400-first (the 1.3/1.5 lesson): out-of-range or
malformed inputs raise ``BadRequestError`` — never a silent clamp, never a
silent unfiltered query.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError

#: Paging bounds. ``previewSize`` is a client concern — previews call
#: with ``pageSize=<previewSize>``; the server only honors pageSize.
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100

#: Wire sort vocabulary → the gateway's logical sort field (the gateway maps
#: ``title`` to the section-specific keyword sub-field).
SORT_FIELDS = {"createdAt": "created_at", "title": "title"}

_ORDERS = ("asc", "desc")

#: Saved-filter chip bound: at most 10 predicate terms per query.
MAX_PREDICATE_KEYS = 10

#: JSON scalar types a predicate value / cursor element may carry (bool is an
#: int subclass, listed for clarity).
_SCALAR_TYPES = (str, int, float, bool)


def parse_page_size(params: dict[str, str]) -> int:
    """``pageSize`` — default 25, max 100; out of range is a typed 400."""
    raw = params.get("pageSize")
    if raw is None or raw == "":
        return DEFAULT_PAGE_SIZE
    try:
        page_size = int(raw)
    except (TypeError, ValueError):
        raise BadRequestError("pageSize must be an integer") from None
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        # Validation-first: never a silent clamp.
        raise BadRequestError(f"pageSize must be between 1 and {MAX_PAGE_SIZE}, got {page_size}")
    return page_size


def parse_sort(params: dict[str, str]) -> tuple[str, str]:
    """Whitelisted ``sort``/``order`` → (logical sort field, order).

    Default is ``createdAt`` descending (newest first). Anything outside the
    whitelist is a typed 400.
    """
    sort = params.get("sort") or "createdAt"
    if sort not in SORT_FIELDS:
        raise BadRequestError(f"sort must be one of: {', '.join(sorted(SORT_FIELDS))}")
    order = params.get("order") or "desc"
    if order not in _ORDERS:
        raise BadRequestError(f"order must be one of: {', '.join(_ORDERS)}")
    return SORT_FIELDS[sort], order


#: The section sort spec always emits exactly TWO keys (the mapped sort field
#: + the relationship_id tiebreak), so a legitimate cursor has exactly two
#: elements — anything else never came from us.
_CURSOR_ARITY = 2

#: Upper bound on the raw cursor param — a real two-element sort-values
#: cursor is far smaller; anything bigger is garbage (and shields json.loads
#: from decompression-bomb-sized inputs).
_MAX_CURSOR_CHARS = 2048


def decode_search_after_cursor(params: dict[str, str]) -> list[Any] | None:
    """Opaque cursor → the OpenSearch ``search_after`` array.

    The cursor is urlsafe-base64 JSON of the sort-values array a previous
    page returned. Anything that does not round-trip to a TWO-element list
    of finite JSON scalars is a typed 400 (never forwarded to OpenSearch —
    schema-valid-but-query-invalid inputs must not become 500s).
    """
    raw = params.get("cursor")
    if raw is None or raw == "":
        return None
    if len(raw) > _MAX_CURSOR_CHARS:
        raise BadRequestError("Invalid cursor")
    try:
        decoded = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
    except (ValueError, TypeError, RecursionError):
        # RecursionError: a deep-nesting bomb inside the b64 payload.
        raise BadRequestError("Invalid cursor") from None
    if not isinstance(decoded, list) or len(decoded) != _CURSOR_ARITY:
        raise BadRequestError("Invalid cursor")
    for v in decoded:
        if v is None:
            continue  # null sort values (missing title keyword) are legitimate
        if not isinstance(v, _SCALAR_TYPES):
            raise BadRequestError("Invalid cursor")
        if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
            # json.loads accepts NaN/Infinity literals; OpenSearch does not.
            raise BadRequestError("Invalid cursor")
    return decoded


def encode_search_after_cursor(search_after: list[Any] | None) -> str | None:
    """The gateway's next ``search_after`` array → opaque wire cursor."""
    if search_after is None:
        return None
    return base64.urlsafe_b64encode(json.dumps(search_after).encode()).decode()


#: Counterpart-type filter bound: at most 10 entity types per section query — the
#: widest shipped relationship type reaches four.
MAX_COUNTERPART_TYPES = 10


def parse_counterpart_types(params: dict[str, str]) -> list[str] | None:
    """``counterpartTypes`` — comma-separated entity-type slugs, or absent.

    Trimmed, de-duplicated in first-seen order, empty entries dropped. An empty
    result after trimming means no filter (the same as absent). More than
    ``MAX_COUNTERPART_TYPES`` distinct values is a typed 400 — never a silent
    truncation, which would filter to a set the caller did not ask for.
    """
    raw = params.get("counterpartTypes")
    if raw is None or raw == "":
        return None
    if len(raw) > _MAX_CURSOR_CHARS:
        raise BadRequestError(f"counterpartTypes supports at most {MAX_COUNTERPART_TYPES} types")
    seen: list[str] = []
    for part in raw.split(","):
        slug = part.strip()
        if slug and slug not in seen:
            seen.append(slug)
    if len(seen) > MAX_COUNTERPART_TYPES:
        raise BadRequestError(f"counterpartTypes supports at most {MAX_COUNTERPART_TYPES} types")
    return seen or None


#: Target-field bound: the names a relationship table's columns read off each counterpart.
#: A table draws at most 12 columns, so 24 names covers a start and an end list on every
#: one that needs both.
MAX_TARGET_FIELDS = 24

#: A field name as the Schema Service writes one. Refusing anything else keeps a caller
#: from naming a path into the row.
_FIELD_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")


def parse_target_fields(params: dict[str, str]) -> list[str] | None:
    """``targetFields`` — comma-separated field names of the counterpart, or absent.

    Trimmed, de-duplicated in first-seen order, empty entries dropped; nothing left means
    none were asked for. A name that is not a plain field name, or more than
    ``MAX_TARGET_FIELDS`` of them, is a typed 400 — never a silent drop, which would
    leave a column empty with nothing said.
    """
    raw = params.get("targetFields")
    if raw is None or raw == "":
        return None
    if len(raw) > _MAX_CURSOR_CHARS:
        raise BadRequestError(f"targetFields supports at most {MAX_TARGET_FIELDS} fields")
    seen: list[str] = []
    for part in raw.split(","):
        name = part.strip()
        if not name or name in seen:
            continue
        if not _FIELD_NAME.match(name):
            raise BadRequestError("targetFields must be plain field names")
        seen.append(name)
    if len(seen) > MAX_TARGET_FIELDS:
        raise BadRequestError(f"targetFields supports at most {MAX_TARGET_FIELDS} fields")
    return seen or None


def parse_predicates(params: dict[str, str]) -> dict[str, Any] | None:
    """``predicates`` — URL-encoded JSON object of saved-filter chip terms.

    Bounds (typed 400 otherwise): valid JSON, an object, at most
    ``MAX_PREDICATE_KEYS`` keys, scalar values only (each becomes ONE term
    filter on ``predicates.{field}``). An empty object means no filter.
    """
    raw = params.get("predicates")
    if raw is None or raw == "":
        return None
    if len(raw) > _MAX_CURSOR_CHARS:
        raise BadRequestError("predicates must be a JSON object")
    try:
        decoded = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        # RecursionError: a deep-nesting bomb ({"a":{"a":{... ) — typed 400.
        raise BadRequestError("predicates must be a JSON object") from None
    if not isinstance(decoded, dict):
        raise BadRequestError("predicates must be a JSON object")
    if len(decoded) > MAX_PREDICATE_KEYS:
        raise BadRequestError(f"predicates supports at most {MAX_PREDICATE_KEYS} fields")
    for field, value in decoded.items():
        if not isinstance(value, _SCALAR_TYPES):
            raise BadRequestError(f"predicates['{field}'] must be a scalar value")
    return decoded or None
