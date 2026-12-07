"""Offset paging for the catalog list routes.

**Why offset and not a DynamoDB key cursor.** Every catalog listing reads a BOUNDED set and
then filters it in memory: ``list_fields`` merges the tenant's own fields with the platform
catalog under one ceiling, and ``origin``/``search`` are applied afterwards (the field route says
so explicitly, and calls the limitation deliberate). A ``LastEvaluatedKey`` cursor describes a
position in a DynamoDB scan, which is not the sequence the caller is paging — the filtered list
is. Handing back a key cursor would resume the wrong sequence and skip or repeat rows the filter
had already moved.

**What this fixes.** All five catalog list routes reported ``hasMore`` from a slice and passed no
cursor at all, so a caller received::

    {"nextCursor": null, "hasMore": true, "pageSize": 50}

which says "there is more and there is no way to ask for it". On a fresh deployment that is not
an edge case: the seeded catalog is 59 fields against a default page size of 50, so **nine
platform fields were unreachable through the API from the moment the environment came up**, and
the response looked well-formed while saying it.

**The cursor is a position, and it is honest about what that costs.** Offset paging over a list
that can change between requests can skip or repeat a row if something is inserted or removed
underneath the caller. That is acceptable HERE and would not be elsewhere: this is a catalog an
author edits deliberately, not a feed, and the alternative — a stable key cursor — cannot express
"position in a filtered projection" at all. Stated rather than hidden so a future unbounded
registry is a known change of assumption.

"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from domain.errors import SchemaValidationError

from shared_utilities import decode_cursor, encode_cursor
from shared_utilities.exceptions import ValidationError

__all__ = [
    "OFFSET_CURSOR_KEY",
    "decode_offset",
    "multi_value_param",
    "offset_page",
    "page_size_param",
    "query_values",
    "sort_items",
    "sort_param",
]

#: The single key inside the opaque cursor payload.
#:
#: Named rather than a bare index so a malformed or foreign cursor is distinguishable from a
#: valid one: a DynamoDB key cursor accidentally passed to one of these routes decodes fine as
#: JSON and would silently read as offset 0 — page 1 served forever, which looks like a client
#: bug and is not.
OFFSET_CURSOR_KEY = "offset"


def decode_offset(cursor: str | None) -> int:
    """The offset a cursor names, or 0 when there is none.

    Raises:
        ValidationError: When the cursor is present but not one of ours. Refused rather than
            defaulted to 0, because defaulting turns "your cursor is wrong" into "here is page 1
            again" — and a client looping on `nextCursor` would then never terminate and never
            learn why.
    """
    if not cursor:
        return 0
    try:
        payload = decode_cursor(cursor)
    except ValueError as exc:
        # The decoder's own text ("Incorrect padding", JSON positions) is an implementation
        # detail and tells the caller nothing it can act on, so it stays in the chain only.
        raise ValidationError(
            "Invalid cursor. Pass the `nextCursor` from a previous page of this same listing, "
            "or omit it for the first page."
        ) from exc
    offset = payload.get(OFFSET_CURSOR_KEY) if isinstance(payload, dict) else None
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValidationError(
            "Invalid cursor: it does not carry a non-negative offset. Pass the `nextCursor` "
            "from a previous page of this same listing, or omit it for the first page."
        )
    return offset


def offset_page(
    items: list[Any], *, offset: int, page_size: int
) -> tuple[list[Any], str | None, bool]:
    """Slice one page out of an already-filtered list.

    Args:
        items: The whole filtered listing, in its final order.
        offset: Where this page starts, from :func:`decode_offset`.
        page_size: How many rows the caller asked for.

    Returns:
        ``(page, next_cursor, has_more)``. ``next_cursor`` is ``None`` exactly when
        ``has_more`` is ``False``, so the two can never disagree — which is the whole defect
        this module exists to remove. An offset past the end yields an empty final page rather
        than an error: a caller holding a cursor into a list that has since shrunk should see
        "no more rows", not a failure.
    """
    page = items[offset : offset + page_size]
    has_more = offset + len(page) < len(items)
    next_cursor = encode_cursor({OFFSET_CURSOR_KEY: offset + len(page)}) if has_more else None
    return page, next_cursor, has_more


def page_size_param(raw: str | None, *, default: int, maximum: int) -> int:
    """The ``pageSize`` query value: absent means ``default``, above ``maximum`` is clamped.

    Zero, a negative number or a non-integer is refused with 422. Each of those used to be
    answered with data (``0`` was clamped to 1, ``abc`` fell back to the default), so a
    caller with a bug got a plausible page and no signal. A value above the maximum is
    still clamped: asking for more than one page holds is an assumption, not an error.
    """
    value = (raw or "").strip()
    if not value:
        return default
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise SchemaValidationError(
            f"pageSize must be a whole number from 1 to {maximum}; got {value!r}.",
            field="pageSize",
        )
    return min(number, maximum)


def multi_value_param(
    name: str, raw_values: Iterable[str | None], allowed: Iterable[str] | None = None
) -> set[str] | None:
    """A comma-separated (or repeated) query parameter as a set, or ``None`` when absent.

    Values are OR-ed by the caller. With ``allowed`` given, an unknown value is a 422 that
    names the parameter and the allowed values, because a misspelt filter value used to
    match nothing and answer an empty page that looked like "no such records".
    """
    values = {part.strip() for raw in raw_values if raw for part in raw.split(",") if part.strip()}
    if not values:
        return None
    if allowed is not None:
        allowed_set = set(allowed)
        unknown = sorted(values - allowed_set)
        if unknown:
            raise SchemaValidationError(
                f"{name} has unknown value(s) {unknown}. Allowed: {sorted(allowed_set)}.",
                field=name,
            )
    return values


def sort_param(raw: str | None, allowed: Iterable[str]) -> tuple[str, bool] | None:
    """``(key, descending)`` from ``sort=key`` or ``sort=-key``, or ``None`` when absent.

    An unknown key is a 422 naming the allowed keys. Ignoring it (the old behaviour, since
    no route read ``sort``) returned the default order, which a client cannot tell apart
    from a sort that worked.
    """
    value = (raw or "").strip()
    if not value:
        return None
    descending = value.startswith("-")
    key = value[1:] if descending else value
    allowed_keys = list(allowed)
    if key not in allowed_keys:
        options = sorted([*allowed_keys, *(f"-{k}" for k in allowed_keys)])
        raise SchemaValidationError(
            f"sort {value!r} is not supported here. Allowed: {options}.",
            field="sort",
        )
    return key, descending


def sort_items(
    items: list[Any],
    sort: tuple[str, bool] | None,
    keys: dict[str, Callable[[Any], Any]],
    tiebreak: Callable[[Any], Any],
) -> list[Any]:
    """``items`` ordered by ``sort``, with ``tiebreak`` making the order total.

    The tie-break is what makes offset paging stable: without it, rows sharing a sort value
    can swap between two requests and a page boundary then skips or repeats one. ``None``
    sorts before every value (after, when descending) instead of raising on comparison.
    Absent ``sort`` returns ``items`` unchanged, so each route's default order is unchanged.
    """
    if sort is None:
        return items
    key, descending = sort
    extract = keys[key]

    def _key(item: Any) -> tuple[Any, ...]:
        value = extract(item)
        if isinstance(value, str):
            value = value.casefold()
        return (value is not None, value if value is not None else 0)

    ordered = sorted(items, key=tiebreak)
    return sorted(ordered, key=_key, reverse=descending)


def query_values(event: Any, name: str) -> list[str]:
    """Every value of one query parameter, whether repeated (``?a=x&a=y``) or single."""
    multi = getattr(event, "multi_value_query_string_parameters", None) or {}
    values = [v for v in (multi.get(name) or []) if v]
    single = event.get_query_string_value(name)
    if single and single not in values:
        values.append(single)
    return values
