"""The six list operations, and parity with Conditional Branch's operators."""

from __future__ import annotations

import importlib.util
import itertools
from pathlib import Path

import ops
import pytest

_CB = Path(__file__).resolve().parents[3] / "conditional-branch" / "1.0.0" / "src" / "handler.py"


def _conditional_branch():
    spec = importlib.util.spec_from_file_location("cb_handler_for_parity", _CB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _outcome(fn, args):
    try:
        return ("ok", fn(*args))
    except (ValueError, TypeError) as exc:
        return ("err", type(exc).__name__)


class TestParityWithConditionalBranch:
    """Filter must match exactly what a Conditional Branch rule would."""

    VALUES = [None, 0, 1, 2.5, -1, "1", "abc", "ABC", "", True, False, [1, "a"], {"k": 1}]

    def test_operator_table_agrees(self) -> None:
        cb = _conditional_branch()
        for field_value, rule_value, operator, value_type in itertools.product(
            self.VALUES,
            [*self.VALUES, "^a", [1, 2, "abc"]],
            sorted(ops.OPERATORS),
            [None, "number", "string", "boolean"],
        ):
            args = (field_value, operator, rule_value, value_type)
            assert _outcome(ops._apply_operator, args) == _outcome(cb._apply_operator, args), (
                field_value,
                operator,
                rule_value,
                value_type,
            )

    def test_path_resolution_agrees(self) -> None:
        cb = _conditional_branch()
        data = {"a": {"b": [{"c": 1}, {"c": 2}]}, "x": 1}
        for path in ["a.b.0.c", "a.b.-1.c", "a.b.9", "a.b.z", "x.y", "a", "missing", "a.b"]:
            assert ops.resolve_path(data, path) == cb._resolve_path(data, path), path


ITEMS = [
    {"id": 1, "label": "cat", "conf": 0.9, "speaker": "A", "dur": 10},
    {"id": 2, "label": "dog", "conf": 0.4, "speaker": "B", "dur": 5},
    {"id": 3, "label": "cat", "conf": 0.7, "speaker": "A", "dur": 3},
    {"id": 4, "label": "bird", "speaker": "B", "dur": "7"},
]


class TestFilter:
    def test_all_and_any(self) -> None:
        conds = [
            {"field": "label", "operator": "eq", "value": "cat"},
            {"field": "conf", "operator": "gte", "value": 0.8},
        ]
        assert [i["id"] for i in ops.filter_items(ITEMS, {"conditions": conds})] == [1]
        got = ops.filter_items(ITEMS, {"conditions": conds, "match": "any"})
        assert [i["id"] for i in got] == [1, 3]

    def test_uncomparable_is_a_non_match(self) -> None:
        conds = [{"field": "conf", "operator": "gt", "value": 0.5}]
        assert [i["id"] for i in ops.filter_items(ITEMS, {"conditions": conds})] == [1, 3]

    def test_bad_conditions(self) -> None:
        with pytest.raises(ops.ListOpsError):
            ops.filter_items(ITEMS, {"conditions": []})
        with pytest.raises(ops.ListOpsError):
            ops.filter_items(ITEMS, {"conditions": [{"field": "a", "operator": "like"}]})


class TestSort:
    def test_ascending_missing_last_and_stable(self) -> None:
        got = ops.sort_items(ITEMS, {"sortKey": "conf"})
        assert [i["id"] for i in got] == [2, 3, 1, 4]
        got = ops.sort_items(ITEMS, {"sortKey": "label"})
        assert [i["id"] for i in got] == [4, 1, 3, 2]  # cat ids 1,3 keep input order

    def test_descending_keeps_missing_last_and_ties_stable(self) -> None:
        assert [
            i["id"] for i in ops.sort_items(ITEMS, {"sortKey": "conf", "descending": True})
        ] == [1, 3, 2, 4]
        got = ops.sort_items(ITEMS, {"sortKey": "label", "descending": True})
        assert [i["id"] for i in got] == [2, 1, 3, 4]

    def test_mixed_types_numbers_before_text(self) -> None:
        assert ops.sort_items([3, "b", 1, "a", True, None], {}) == [1, 3, "a", "b", True, None]


class TestLimit:
    def test_offset_and_count(self) -> None:
        assert ops.limit([1, 2, 3, 4, 5], {"offset": 1, "count": 2}) == [2, 3]
        assert ops.limit([1, 2, 3, 4, 5], {"offset": -2}) == [4, 5]
        assert ops.limit([1, 2], {"count": 5}) == [1, 2]

    def test_bad_values(self) -> None:
        with pytest.raises(ops.ListOpsError):
            ops.limit([1], {"count": -1})
        with pytest.raises(ops.ListOpsError):
            ops.limit([1], {"count": "x"})


class TestDedupe:
    def test_by_key_first_wins(self) -> None:
        assert [i["id"] for i in ops.dedupe(ITEMS, {"dedupeKey": "label"})] == [1, 2, 4]

    def test_whole_items(self) -> None:
        assert ops.dedupe([{"a": 1, "b": 2}, {"b": 2, "a": 1}, 1, 1], {}) == [{"a": 1, "b": 2}, 1]


class TestFlatten:
    PEOPLE = [
        {"name": "Ann", "appearances": [{"start": 1}, {"start": 5, "name": "override"}]},
        {"name": "Bo", "appearances": []},
        {"name": "Cy"},
    ]

    def test_children_only(self) -> None:
        assert ops.flatten(self.PEOPLE, {"childPath": "appearances"}) == [
            {"start": 1},
            {"start": 5, "name": "override"},
        ]

    def test_keep_parent_fields_child_wins(self) -> None:
        got = ops.flatten(self.PEOPLE, {"childPath": "appearances", "keepParentFields": True})
        assert got == [{"name": "Ann", "start": 1}, {"name": "override", "start": 5}]

    def test_child_path_required(self) -> None:
        with pytest.raises(ops.ListOpsError):
            ops.flatten(self.PEOPLE, {})


class TestGroup:
    def test_aggregates(self) -> None:
        aggs = [
            {"op": "count", "as": "n"},
            {"op": "sum", "field": "dur", "as": "talk"},
            {"op": "avg", "field": "conf", "as": "mean_conf"},
            {"op": "collect", "field": "label", "as": "labels"},
            {"op": "max", "field": "conf"},
        ]
        got = ops.group(ITEMS, {"groupKey": "speaker", "aggregates": aggs})
        assert got == [
            {"key": "A", "n": 2, "talk": 13.0, "mean_conf": pytest.approx(0.8),
             "labels": ["cat", "cat"], "max_conf": 0.9},
            {"key": "B", "n": 2, "talk": 12.0, "mean_conf": 0.4,
             "labels": ["dog", "bird"], "max_conf": 0.4},
        ]  # fmt: skip

    def test_no_key_summarises_the_list(self) -> None:
        assert ops.group(ITEMS, {}) == [{"count": 4}]

    def test_bad_aggregates(self) -> None:
        with pytest.raises(ops.ListOpsError):
            ops.group(ITEMS, {"aggregates": [{"op": "median", "field": "dur"}]})
        with pytest.raises(ops.ListOpsError):
            ops.group(ITEMS, {"aggregates": [{"op": "sum"}]})


def test_operations_do_not_mutate_their_input() -> None:
    import copy

    snapshot = copy.deepcopy(ITEMS)
    for config in (
        {"conditions": [{"field": "id", "operator": "gt", "value": 1}]},
        {"sortKey": "id", "descending": True},
        {"count": 1},
        {"dedupeKey": "label"},
        {"groupKey": "speaker"},
    ):
        for run in ops.OPERATIONS.values():
            try:
                run(ITEMS, config)
            except ops.ListOpsError:
                pass
    assert snapshot == ITEMS
