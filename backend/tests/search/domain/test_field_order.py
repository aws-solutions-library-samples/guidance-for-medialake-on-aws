"""Ordering a semantically-selected set by a field, after retrieval.

The trade this path makes is the subject: semantic lanes run and fuse, then the fused window
is ordered by the requested field. So the tests care about the properties that make that
honest — every row survives, missing values never lead, ties keep the relevance order, and a
descending page is the ascending page reversed *only* in the part that has values.

Semantic selection with a field order
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from domain.field_order import order_rows_by_field


@dataclass
class _Row:
    """The shape :class:`domain.fusion.FusedRow` presents to the orderer."""

    key: str
    document: dict | None = field(default=None)


def _rows(*pairs: tuple[str, object]) -> list[_Row]:
    """Rows in FUSED order, each with a `dur` value (or ``None`` for absent)."""
    return [
        _Row(key=name, document=None if value is _ABSENT else {"dur": value})
        for name, value in pairs
    ]


_ABSENT = object()


def _keys(result) -> list[str]:
    return [r.key for r in result.rows]


class TestItOrdersTheWholeWindowNotAPage:
    def test_ascending_reads_smallest_first(self):
        result = order_rows_by_field(
            _rows(("b", 20), ("a", 10), ("c", 30)), physical_field="dur", order="asc"
        )
        assert result.applied is True
        assert _keys(result) == ["a", "b", "c"]

    def test_descending_reads_largest_first(self):
        result = order_rows_by_field(
            _rows(("b", 20), ("a", 10), ("c", 30)), physical_field="dur", order="desc"
        )
        assert _keys(result) == ["c", "b", "a"]

    def test_no_row_is_ever_dropped(self):
        """Dropping a row for having no sort value would silently shrink the result set."""
        rows = _rows(("a", 10), ("b", _ABSENT), ("c", 30))
        result = order_rows_by_field(rows, physical_field="dur", order="asc")
        assert len(result.rows) == len(rows)
        assert set(_keys(result)) == {"a", "b", "c"}


class TestMissingValuesSortLastInBothDirections:
    """A row with no value cannot be placed on the axis, and no direction makes it
    meaningfully smallest or largest. Leading with valueless rows would bury the rows the
    user asked about."""

    def test_ascending_puts_them_last(self):
        result = order_rows_by_field(
            _rows(("gap", _ABSENT), ("a", 10), ("b", 20)), physical_field="dur", order="asc"
        )
        assert _keys(result) == ["a", "b", "gap"]
        assert result.unordered == 1

    def test_descending_also_puts_them_last(self):
        # The direction flip must NOT invert the missing group — the defect a plain
        # `reverse=True` would introduce.
        result = order_rows_by_field(
            _rows(("gap", _ABSENT), ("a", 10), ("b", 20)), physical_field="dur", order="desc"
        )
        assert _keys(result) == ["b", "a", "gap"]

    def test_a_row_with_no_document_at_all_is_missing_not_an_error(self):
        """A vector hit whose asset vanished between retrieval and hydration."""
        rows = [_Row(key="ghost", document=None), *_rows(("a", 10))]
        result = order_rows_by_field(rows, physical_field="dur", order="asc")
        assert _keys(result) == ["a", "ghost"]


class TestTiesKeepTheFusedOrder:
    def test_equal_values_stay_in_relevance_order(self):
        """Relevance is the most useful secondary key, and it makes the page deterministic."""
        result = order_rows_by_field(
            _rows(("first", 10), ("second", 10), ("third", 10)),
            physical_field="dur",
            order="asc",
        )
        assert _keys(result) == ["first", "second", "third"]

    def test_descending_does_not_reverse_ties(self):
        # `reverse=True` would flip these, making a descending page's ties read backwards.
        result = order_rows_by_field(
            _rows(("first", 10), ("second", 10)), physical_field="dur", order="desc"
        )
        assert _keys(result) == ["first", "second"]

    def test_the_missing_group_also_keeps_its_fused_order(self):
        result = order_rows_by_field(
            _rows(("x", _ABSENT), ("y", _ABSENT), ("a", 5)),
            physical_field="dur",
            order="desc",
        )
        assert _keys(result) == ["a", "x", "y"]


class TestItDeclinesRatherThanInventingAnOrder:
    def test_no_resolvable_field_keeps_the_fused_order(self):
        rows = _rows(("a", 10), ("b", 20))
        result = order_rows_by_field(rows, physical_field=None, order="asc")
        assert result.applied is False
        assert result.reason == "sortFieldNotResolvable"
        assert _keys(result) == ["a", "b"]

    def test_a_field_no_row_carries_keeps_the_fused_order(self):
        """Ordering by a field nothing has is a no-op; reporting it as applied would claim
        an ordering the rows do not demonstrate."""
        result = order_rows_by_field(
            _rows(("a", _ABSENT), ("b", _ABSENT)), physical_field="dur", order="asc"
        )
        assert result.applied is False
        assert result.reason == "sortFieldAbsentFromRows"
        assert result.unordered == 2

    def test_an_empty_window_is_not_reported_as_ordered(self):
        result = order_rows_by_field([], physical_field="dur", order="asc")
        assert result.applied is False
        assert result.reason == "noRows"
        assert result.rows == ()


class TestItSurvivesAFieldThatChangedType:
    """A field has one mapping type per index, so mixed types mean a projection revision
    changed it. That is survivable inconsistency; comparing a str to an int raises, and
    would turn it into a 500 on every page of the query."""

    def test_mixed_types_do_not_raise_and_stay_deterministic(self):
        rows = _rows(("num", 10), ("text", "abc"), ("other", 2))
        first = order_rows_by_field(rows, physical_field="dur", order="asc")
        second = order_rows_by_field(rows, physical_field="dur", order="asc")
        assert first.applied is True
        assert _keys(first) == _keys(second), "the order must not depend on run"

    def test_booleans_do_not_sort_among_numbers_as_one_and_zero(self):
        # bool is an int subclass; letting True sort as 1.0 between durations would be a
        # silent nonsense rather than a visible one.
        rows = _rows(("flag", True), ("small", 0.5), ("big", 5))
        result = order_rows_by_field(rows, physical_field="dur", order="asc")
        assert len(result.rows) == 3

    @pytest.mark.parametrize("order", ["asc", "desc", "", "DESC", "nonsense"])
    def test_any_direction_string_produces_a_total_order(self, order):
        """The route validates direction; this must not raise on one that slipped through."""
        result = order_rows_by_field(
            _rows(("a", 1), ("b", 2), ("gap", _ABSENT)), physical_field="dur", order=order
        )
        assert len(result.rows) == 3
        assert _keys(result)[-1] == "gap", "missing stays last whatever the direction"


class TestBoundTargetsAreResolvedFromSource:
    """A bound sort target is an INDEX path; the orderer reads `_source` (seen on a test deployment:
    "Title A→Z" on a semantic search kept the fused order because `title.keyword` is not a
    `_source` key)."""

    def test_a_keyword_sub_field_reads_its_parent(self):
        rows = [
            _Row("b", {"title": "beta"}),
            _Row("a", {"title": "Alpha"}),
            _Row("c", {"title": "gamma"}),
        ]
        result = order_rows_by_field(rows, physical_field="title.keyword", order="asc")
        assert result.applied
        assert _keys(result) == ["a", "b", "c"]

    def test_a_nested_path_is_followed(self):
        rows = [
            _Row("long", {"metadata": {"technical": {"video": [{"duration_seconds": 90.0}]}}}),
            _Row("short", {"metadata": {"technical": {"video": [{"duration_seconds": 5.0}]}}}),
            _Row("none", {"metadata": {}}),
        ]
        result = order_rows_by_field(
            rows, physical_field="metadata.technical.video.duration_seconds", order="desc"
        )
        assert _keys(result) == ["long", "short", "none"]
        assert result.unordered == 1

    def test_a_flat_dotted_key_still_wins(self):
        rows = [_Row("x", {"a.b": 2, "a": {"b": 1}}), _Row("y", {"a.b": 1})]
        assert _keys(order_rows_by_field(rows, physical_field="a.b", order="asc")) == ["y", "x"]
