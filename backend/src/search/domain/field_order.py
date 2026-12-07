"""Order a semantically-selected set by a field, after retrieval.

WHY THIS EXISTS
---------------
A field sort and semantic retrieval cannot both be delegated to the index. The index-side
field sort works by merge-sorting each channel's natively sorted lane, which needs a sort
value per row; a vector lane is ordered by cosine similarity and has none. So the read path
used to resolve the conflict by dropping the vector lanes entirely, which on a
natural-language query left only BM25 over titles and tags — and therefore, routinely,
nothing at all. "Sort these semantic results by duration" answered with an empty page.

This module is the other resolution: let the semantic lanes run and fuse as they always do,
then order the SELECTED SET by the requested field in process. The rows are already in hand
with their documents attached, so the ordering costs no extra round trip.

WHAT IT IS AND IS NOT
---------------------
It is a **globally correct order over a relevance-bounded selection**, and the bound is the
honest part: the selection is the fused window (``fusion.depth``), so this answers "of the
N most relevant matches, show them oldest-first" — not "the oldest matching asset in the
corpus". Those are different questions and only one of them is answerable without giving up
semantic matching, which is exactly the trade this path makes explicit rather than silently.

It is NOT a per-page sort. Ordering one page of a relevance-ordered set would put a row on
page 2 that belongs on page 1, and paging would appear to jump backwards. The whole fused
window is ordered here, before any page is cut, so every page is a slice of one ordering —
and because the ordering is materialized, later pages read that same slice sequence.

MISSING VALUES SORT LAST, IN BOTH DIRECTIONS
--------------------------------------------
A row whose document has no value for the field cannot be placed on the axis, and there is
no direction in which "absent" is meaningfully smallest or largest. Sorting them to the end
either way keeps the rows the user asked about at the top: ascending by duration should not
open with every asset whose duration was never extracted. This deliberately differs from
OpenSearch's ``missing`` default (``_last`` for ascending, ``_first`` for descending), because
a *fused* set mixes document kinds — a segment row legitimately has no asset-level duration —
so descending would otherwise lead with rows that are absent rather than large.

Ties, and the whole missing group, keep their FUSED order. That makes the result
deterministic for a given query and keeps relevance as the secondary key, which is the most
useful thing to fall back to when the primary key cannot separate two rows.

Semantic selection with a field order
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

__all__ = ["FieldOrderResult", "order_rows_by_field"]


class FieldOrderResult:
    """The reordered rows, and whether the field could order anything at all."""

    __slots__ = ("applied", "reason", "rows", "unordered")

    def __init__(
        self,
        rows: tuple[Any, ...],
        *,
        applied: bool,
        unordered: int,
        reason: str | None = None,
    ) -> None:
        self.rows = rows
        #: False when the ordering was not applied; ``rows`` is then the input, unchanged.
        self.applied = applied
        #: Rows with no value for the field, which sorted to the end.
        self.unordered = unordered
        #: Why it was not applied, for the plan. ``None`` when it was.
        self.reason = reason


def _sort_value(row: Any, physical: str) -> Any:
    """The row's value for ``physical``, or ``None`` when it has none.

    Reads the DOCUMENT rather than any projected row field: the fused row's document is the
    index ``_source``, which is where a bound sort field's value actually lives. A row with
    no document at all (a vector hit whose asset was deleted between retrieval and hydration)
    is treated as missing rather than as an error.

    A list is reduced to its first element, matching how a sort behaves on a multi-valued
    field when no explicit mode is set — not because first is meaningful, but because
    comparing a list against a scalar raises and would fail the whole request over one row.
    """
    document = getattr(row, "document", None)
    if not isinstance(document, dict):
        return None
    value = _lookup(document, physical)
    if value is None:
        # A multi-field sub-field (`title.keyword`) is an INDEX-side view of its parent and
        # never appears in `_source`. Bound sort targets name it because the index sorts on
        # it, so read the parent's value — the same string the sub-field indexes. Without
        # this every keyword-backed sort (title, …) read as "no value" on every row and the
        # fused order was kept under a "Title A→Z" label.
        for suffix in _MULTI_FIELD_SUFFIXES:
            if physical.endswith(suffix):
                value = _lookup(document, physical.removesuffix(suffix))
                break
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


#: Sub-field names the projections declare under text fields (`_text_with_keyword`).
_MULTI_FIELD_SUFFIXES: tuple[str, ...] = (".keyword",)


def _lookup(document: dict, physical: str) -> Any:
    """``physical`` from ``document``: a flat key first, then a dotted path through objects.

    Bound fields are often nested (``metadata.technical.video.duration_seconds``), and
    ``_source`` keeps them as nested objects. A list of objects along the path takes the
    first element's value, the same reduction applied to a multi-valued leaf.
    """
    if physical in document:
        return document[physical]
    node: Any = document
    for part in physical.split("."):
        if isinstance(node, (list, tuple)):
            node = node[0] if node else None
        if not isinstance(node, dict):
            return None
        node = node.get(part)
        if node is None:
            return None
    return node


def _comparable(value: Any) -> tuple[int, float, str]:
    """A total order over the value space a single field can actually hold.

    A field has ONE mapping type per index, so in practice every present value here is the
    same type and this is a plain comparison. The tuple exists for the case that assumption
    does not hold — a projection revision that changed a field's type, or a document written
    before it did — where comparing a ``str`` to an ``int`` raises ``TypeError`` and would
    turn a survivable inconsistency into a 500 on every page of that query.

    Numbers sort before strings when both appear. That is arbitrary, and it is only reachable
    through the inconsistency above; what matters is that it is TOTAL and STABLE, so the
    ordering is still deterministic rather than dependent on which rows a page happened to
    contain.
    """
    if isinstance(value, bool):
        # Before the numeric branch: bool is an int subclass, and True/False sorting among
        # durations would be a silent nonsense rather than a visible one.
        return (0, float(value), "")
    if isinstance(value, (int, float)):
        return (0, float(value), "")
    return (1, 0.0, str(value))


def order_rows_by_field(
    rows: Sequence[Any],
    *,
    physical_field: str | None,
    order: str,
) -> FieldOrderResult:
    """Order ``rows`` by ``physical_field``, missing values last, ties by fused position.

    Args:
        rows: The fused rows, in fused order, each carrying its ``document``.
        physical_field: The document field to read. ``None`` means the sort key resolved to
            no field (relevance, or a schema field bound by no targeted projection), in which
            case the fused order is kept and ``applied`` is False.
        order: ``"asc"`` or ``"desc"``. Anything else is treated as ``"desc"``, matching the
            route's own default rather than raising on a value the route already validated.

    Returns:
        A :class:`FieldOrderResult`. ``rows`` is always a tuple, and is the input order when
        the ordering could not be applied — this never returns fewer rows than it was given,
        because dropping a row for having no sort value would silently shrink a result set.
    """
    materialized = tuple(rows)
    if physical_field is None:
        return FieldOrderResult(
            materialized, applied=False, unordered=0, reason="sortFieldNotResolvable"
        )
    if not materialized:
        # Nothing to order, and reporting this as applied would claim an ordering over an
        # empty set that no row demonstrates.
        return FieldOrderResult(materialized, applied=False, unordered=0, reason="noRows")

    descending = order != "asc"

    decorated: list[tuple[int, tuple[int, float, str], int, Any]] = []
    unordered = 0
    for position, row in enumerate(materialized):
        value = _sort_value(row, physical_field)
        missing = value is None
        if missing:
            unordered += 1
        decorated.append(
            (
                # Missing last in BOTH directions, so this leads the key and is never
                # inverted by the direction flip below.
                1 if missing else 0,
                _comparable(value),
                position,
                row,
            )
        )

    if unordered == len(materialized):
        # Not one row carries the field. Ordering by it would be a no-op presented as an
        # ordering, so the fused order is kept and the caller can say why.
        return FieldOrderResult(
            materialized, applied=False, unordered=unordered, reason="sortFieldAbsentFromRows"
        )

    def key(item: tuple[int, tuple[int, float, str], int, Any]):
        missing, comparable, position, _row = item
        if descending:
            # Negate the comparable rather than reverse-sorting the whole list: `reverse=True`
            # would also invert the missing-last group and the fused-position tiebreak, so a
            # descending page would lead with valueless rows and break ties backwards.
            numeric_kind, numeric, text = comparable
            return (missing, -numeric_kind, -numeric, _Descending(text), position)
        return (missing, *comparable, position)

    decorated.sort(key=key)
    return FieldOrderResult(tuple(item[3] for item in decorated), applied=True, unordered=unordered)


class _Descending:
    """A string wrapper that compares backwards, so text can descend without ``reverse``.

    Needed because the descending key negates its numeric components, and there is no
    arithmetic equivalent for a string. Reversing the whole sort instead would invert the
    missing-last group and the fused-position tiebreak along with it.
    """

    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        self.value = value

    def __lt__(self, other: _Descending) -> bool:
        return other.value < self.value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Descending) and other.value == self.value
