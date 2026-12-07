"""Unit tests for the conditional-branch pipeline node (1.0.0).

Tests cover all 13 operators (match + no-match), first-match-wins, default
fallthrough, type coercion (string/number/boolean), exists/notExists,
contains (string and list), in-list, startsWith, endsWith, regex (match +
ReDoS-length short-circuit), missing field (path absent), and that
routing_key is correctly set to ``branch_{id}`` or ``default``.

Run with:
    PYTHONPATH=layers/node-middleware-python/python pytest \
        extensions/nodes/conditional-branch/1.0.0/tests/ -q
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Add src to path for the handler import
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import _resolve_path, handler  # noqa: E402


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeNodeContext:
    """Minimal NodeContext fake for testing."""

    pipeline_id: str = "pipe-test"
    execution_id: str = "exec-test"
    correlation_id: str = "corr-test"
    tenant_id: str = "t-test"
    node_id: str = "conditional-branch"
    instance_id: str = "n_cb_01"
    version: str = "1.0.0"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    models: Any = None
    logger: Any = field(default_factory=MagicMock)
    data_bucket: str = "mlake-dev-pipeline-data"
    execution_prefix: str = "executions/t-test/pipe-test/exec-test/"


@dataclass
class FakeNodeInput:
    """Minimal NodeInput fake for testing."""

    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_upstream"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def make_ctx(branches: list[dict], data: dict | None = None) -> FakeNodeContext:
    ctx = FakeNodeContext(logger=MagicMock())
    ctx.config = {"branches": branches}
    return ctx


def make_inputs(data: dict | None = None) -> FakeNodeInput:
    return FakeNodeInput(data=data or {})


def run(branches: list[dict], data: dict) -> str:
    """Helper: returns routing_key from handler.__wrapped__."""
    ctx = make_ctx(branches)
    inputs = make_inputs(data)
    result = handler.__wrapped__(ctx, inputs)
    return result.routing_key


# ---------------------------------------------------------------------------
# Tests: operator eq
# ---------------------------------------------------------------------------


class TestOperatorEq:
    def test_eq_matches(self):
        branches = [{"id": "a", "label": "A", "field": "status", "operator": "eq", "value": "active"}]
        assert run(branches, {"status": "active"}) == "branch_a"

    def test_eq_no_match_routes_default(self):
        branches = [{"id": "a", "label": "A", "field": "status", "operator": "eq", "value": "active"}]
        assert run(branches, {"status": "archived"}) == "default"

    def test_eq_with_number_coercion(self):
        branches = [{"id": "n", "label": "N", "field": "score", "operator": "eq", "value": 42, "value_type": "number"}]
        assert run(branches, {"score": 42.0}) == "branch_n"

    def test_eq_with_boolean_coercion_true(self):
        branches = [{"id": "b", "label": "B", "field": "active", "operator": "eq", "value": True, "value_type": "boolean"}]
        assert run(branches, {"active": True}) == "branch_b"

    def test_eq_with_boolean_coercion_false(self):
        branches = [{"id": "b", "label": "B", "field": "active", "operator": "eq", "value": False, "value_type": "boolean"}]
        assert run(branches, {"active": False}) == "branch_b"

    def test_eq_string_coercion_both_sides(self):
        # value_type=string → str(field) == str(value)
        branches = [{"id": "s", "label": "S", "field": "code", "operator": "eq", "value": "99", "value_type": "string"}]
        assert run(branches, {"code": "99"}) == "branch_s"


# ---------------------------------------------------------------------------
# Tests: operator ne
# ---------------------------------------------------------------------------


class TestOperatorNe:
    def test_ne_matches_when_different(self):
        branches = [{"id": "a", "label": "A", "field": "status", "operator": "ne", "value": "active"}]
        assert run(branches, {"status": "archived"}) == "branch_a"

    def test_ne_no_match_when_equal(self):
        branches = [{"id": "a", "label": "A", "field": "status", "operator": "ne", "value": "active"}]
        assert run(branches, {"status": "active"}) == "default"


# ---------------------------------------------------------------------------
# Tests: numeric operators gt / gte / lt / lte
# ---------------------------------------------------------------------------


class TestNumericOperators:
    def test_gt_matches(self):
        branches = [{"id": "h", "label": "H", "field": "score", "operator": "gt", "value": 50}]
        assert run(branches, {"score": 75}) == "branch_h"

    def test_gt_no_match_at_boundary(self):
        branches = [{"id": "h", "label": "H", "field": "score", "operator": "gt", "value": 50}]
        assert run(branches, {"score": 50}) == "default"

    def test_gte_matches_at_boundary(self):
        branches = [{"id": "g", "label": "G", "field": "score", "operator": "gte", "value": 50}]
        assert run(branches, {"score": 50}) == "branch_g"

    def test_gte_no_match_below(self):
        branches = [{"id": "g", "label": "G", "field": "score", "operator": "gte", "value": 50}]
        assert run(branches, {"score": 49}) == "default"

    def test_lt_matches(self):
        branches = [{"id": "l", "label": "L", "field": "score", "operator": "lt", "value": 50}]
        assert run(branches, {"score": 10}) == "branch_l"

    def test_lt_no_match_at_boundary(self):
        branches = [{"id": "l", "label": "L", "field": "score", "operator": "lt", "value": 50}]
        assert run(branches, {"score": 50}) == "default"

    def test_lte_matches_at_boundary(self):
        branches = [{"id": "le", "label": "LE", "field": "score", "operator": "lte", "value": 50}]
        assert run(branches, {"score": 50}) == "branch_le"

    def test_numeric_non_numeric_field_no_match(self):
        # Non-numeric field → no match, never raise
        branches = [{"id": "h", "label": "H", "field": "score", "operator": "gt", "value": 50}]
        assert run(branches, {"score": "not-a-number"}) == "default"

    def test_numeric_missing_field_no_match(self):
        branches = [{"id": "h", "label": "H", "field": "score", "operator": "gt", "value": 50}]
        assert run(branches, {}) == "default"

    def test_numeric_string_value_coerced(self):
        # value stored as string "50.0" with value_type=number → coerce to float
        branches = [{"id": "h", "label": "H", "field": "score", "operator": "gt", "value": "50.0", "value_type": "number"}]
        assert run(branches, {"score": 75}) == "branch_h"


# ---------------------------------------------------------------------------
# Tests: exists / notExists
# ---------------------------------------------------------------------------


class TestExistsNotExists:
    def test_exists_matches_present_field(self):
        branches = [{"id": "e", "label": "E", "field": "name", "operator": "exists"}]
        assert run(branches, {"name": "Alice"}) == "branch_e"

    def test_exists_matches_field_with_none_value(self):
        # Field key present but value is None — should NOT match "exists"
        branches = [{"id": "e", "label": "E", "field": "name", "operator": "exists"}]
        # None is returned by _resolve_path when key is absent, so key=None value means absent
        # Actually our _resolve_path returns None for BOTH absent and None-valued fields
        # Spec says "field is not None / path present"
        # Since we can't distinguish absent from None after resolve, exists = resolved is not None
        assert run(branches, {"name": None}) == "default"

    def test_exists_no_match_absent_field(self):
        branches = [{"id": "e", "label": "E", "field": "name", "operator": "exists"}]
        assert run(branches, {}) == "default"

    def test_not_exists_matches_absent_field(self):
        branches = [{"id": "ne", "label": "NE", "field": "name", "operator": "notExists"}]
        assert run(branches, {}) == "branch_ne"

    def test_not_exists_no_match_present_field(self):
        branches = [{"id": "ne", "label": "NE", "field": "name", "operator": "notExists"}]
        assert run(branches, {"name": "Alice"}) == "default"

    def test_exists_on_nested_path(self):
        branches = [{"id": "e", "label": "E", "field": "asset.status", "operator": "exists"}]
        assert run(branches, {"asset": {"status": "active"}}) == "branch_e"

    def test_not_exists_on_nested_path(self):
        branches = [{"id": "ne", "label": "NE", "field": "asset.status", "operator": "notExists"}]
        assert run(branches, {"asset": {}}) == "branch_ne"


# ---------------------------------------------------------------------------
# Tests: contains
# ---------------------------------------------------------------------------


class TestContains:
    def test_contains_string_match(self):
        branches = [{"id": "c", "label": "C", "field": "title", "operator": "contains", "value": "quick"}]
        assert run(branches, {"title": "The quick brown fox"}) == "branch_c"

    def test_contains_string_no_match(self):
        branches = [{"id": "c", "label": "C", "field": "title", "operator": "contains", "value": "slow"}]
        assert run(branches, {"title": "The quick brown fox"}) == "default"

    def test_contains_list_match(self):
        branches = [{"id": "c", "label": "C", "field": "tags", "operator": "contains", "value": "urgent"}]
        assert run(branches, {"tags": ["news", "urgent", "breaking"]}) == "branch_c"

    def test_contains_list_no_match(self):
        branches = [{"id": "c", "label": "C", "field": "tags", "operator": "contains", "value": "sports"}]
        assert run(branches, {"tags": ["news", "urgent"]}) == "default"

    def test_contains_non_string_field_no_match(self):
        # field is neither str nor list → no match
        branches = [{"id": "c", "label": "C", "field": "count", "operator": "contains", "value": "5"}]
        assert run(branches, {"count": 5}) == "default"


# ---------------------------------------------------------------------------
# Tests: startsWith / endsWith
# ---------------------------------------------------------------------------


class TestStartsWithEndsWith:
    def test_starts_with_match(self):
        branches = [{"id": "s", "label": "S", "field": "path", "operator": "startsWith", "value": "/api/"}]
        assert run(branches, {"path": "/api/users"}) == "branch_s"

    def test_starts_with_no_match(self):
        branches = [{"id": "s", "label": "S", "field": "path", "operator": "startsWith", "value": "/admin/"}]
        assert run(branches, {"path": "/api/users"}) == "default"

    def test_ends_with_match(self):
        branches = [{"id": "e", "label": "E", "field": "filename", "operator": "endsWith", "value": ".mp4"}]
        assert run(branches, {"filename": "video.mp4"}) == "branch_e"

    def test_ends_with_no_match(self):
        branches = [{"id": "e", "label": "E", "field": "filename", "operator": "endsWith", "value": ".png"}]
        assert run(branches, {"filename": "video.mp4"}) == "default"

    def test_starts_with_coerces_to_string(self):
        branches = [{"id": "s", "label": "S", "field": "code", "operator": "startsWith", "value": "42"}]
        assert run(branches, {"code": 42}) == "branch_s"

    def test_ends_with_coerces_to_string(self):
        branches = [{"id": "e", "label": "E", "field": "code", "operator": "endsWith", "value": "2"}]
        assert run(branches, {"code": 42}) == "branch_e"


# ---------------------------------------------------------------------------
# Tests: in-list
# ---------------------------------------------------------------------------


class TestInOperator:
    def test_in_matches_when_field_in_list(self):
        branches = [{"id": "i", "label": "I", "field": "status", "operator": "in", "value": ["active", "pending"]}]
        assert run(branches, {"status": "active"}) == "branch_i"

    def test_in_no_match_when_field_not_in_list(self):
        branches = [{"id": "i", "label": "I", "field": "status", "operator": "in", "value": ["active", "pending"]}]
        assert run(branches, {"status": "archived"}) == "default"

    def test_in_with_number_coercion(self):
        # value_type=number → coerce field to float, then check if in list
        branches = [{"id": "i", "label": "I", "field": "code", "operator": "in", "value": [1, 2, 3], "value_type": "number"}]
        assert run(branches, {"code": 2}) == "branch_i"

    def test_in_empty_list_no_match(self):
        branches = [{"id": "i", "label": "I", "field": "status", "operator": "in", "value": []}]
        assert run(branches, {"status": "active"}) == "default"


# ---------------------------------------------------------------------------
# Tests: regex
# ---------------------------------------------------------------------------


class TestRegexOperator:
    def test_regex_matches(self):
        branches = [{"id": "r", "label": "R", "field": "email", "operator": "regex", "value": r"^[^@]+@[^@]+\.[^@]+$"}]
        assert run(branches, {"email": "user@example.com"}) == "branch_r"

    def test_regex_no_match(self):
        branches = [{"id": "r", "label": "R", "field": "email", "operator": "regex", "value": r"^[^@]+@[^@]+\.[^@]+$"}]
        assert run(branches, {"email": "not-an-email"}) == "default"

    def test_regex_invalid_pattern_treated_as_no_match(self):
        # A non-compiling pattern must not crash — just no match
        branches = [{"id": "r", "label": "R", "field": "val", "operator": "regex", "value": r"[invalid("}]
        assert run(branches, {"val": "anything"}) == "default"

    def test_regex_redos_length_short_circuit(self):
        # Input longer than 10000 chars → short-circuits, no match (never crashes)
        branches = [{"id": "r", "label": "R", "field": "val", "operator": "regex", "value": r"a+"}]
        long_value = "a" * 10001
        assert run(branches, {"val": long_value}) == "default"

    def test_regex_exactly_at_limit_short_circuits(self):
        # 10001 chars: short-circuit (no match)
        branches = [{"id": "r", "label": "R", "field": "val", "operator": "regex", "value": r"a+"}]
        assert run(branches, {"val": "a" * 10001}) == "default"

    def test_regex_just_below_limit_matches(self):
        # 10000 chars at limit: still evaluated (implementation uses > 10000 to skip)
        branches = [{"id": "r", "label": "R", "field": "val", "operator": "regex", "value": r"a+"}]
        assert run(branches, {"val": "a" * 10000}) == "branch_r"

    def test_regex_coerces_field_to_string(self):
        branches = [{"id": "r", "label": "R", "field": "code", "operator": "regex", "value": r"^\d+$"}]
        assert run(branches, {"code": 12345}) == "branch_r"


# ---------------------------------------------------------------------------
# Tests: first-match-wins
# ---------------------------------------------------------------------------


class TestFirstMatchWins:
    def test_first_match_wins(self):
        branches = [
            {"id": "first", "label": "First", "field": "status", "operator": "eq", "value": "active"},
            {"id": "second", "label": "Second", "field": "status", "operator": "eq", "value": "active"},
        ]
        assert run(branches, {"status": "active"}) == "branch_first"

    def test_second_branch_fires_when_first_no_match(self):
        branches = [
            {"id": "first", "label": "First", "field": "status", "operator": "eq", "value": "active"},
            {"id": "second", "label": "Second", "field": "status", "operator": "eq", "value": "archived"},
        ]
        assert run(branches, {"status": "archived"}) == "branch_second"

    def test_default_when_no_branch_matches(self):
        branches = [
            {"id": "a", "label": "A", "field": "status", "operator": "eq", "value": "active"},
            {"id": "b", "label": "B", "field": "status", "operator": "eq", "value": "pending"},
        ]
        assert run(branches, {"status": "archived"}) == "default"


# ---------------------------------------------------------------------------
# Tests: missing field (dot-path absent)
# ---------------------------------------------------------------------------


class TestMissingField:
    def test_missing_top_level_field_no_match(self):
        branches = [{"id": "a", "label": "A", "field": "status", "operator": "eq", "value": "active"}]
        assert run(branches, {}) == "default"

    def test_missing_nested_field_no_match(self):
        branches = [{"id": "a", "label": "A", "field": "asset.status", "operator": "eq", "value": "active"}]
        assert run(branches, {"asset": {}}) == "default"

    def test_missing_deeply_nested_no_match(self):
        branches = [{"id": "a", "label": "A", "field": "a.b.c", "operator": "eq", "value": "x"}]
        assert run(branches, {"a": {"b": {}}}) == "default"

    def test_non_dict_intermediate_no_match(self):
        # "a.b" where a=5 (non-dict) → no match
        branches = [{"id": "a", "label": "A", "field": "a.b", "operator": "eq", "value": "x"}]
        assert run(branches, {"a": 5}) == "default"


# ---------------------------------------------------------------------------
# Tests: routing_key format
# ---------------------------------------------------------------------------


class TestRoutingKeyFormat:
    def test_routing_key_is_branch_id(self):
        branches = [{"id": "my-branch", "label": "My Branch", "field": "x", "operator": "eq", "value": "1"}]
        ctx = make_ctx(branches)
        inputs = make_inputs({"x": "1"})
        result = handler.__wrapped__(ctx, inputs)
        assert result.routing_key == "branch_my-branch"

    def test_routing_key_is_default_on_no_match(self):
        branches = [{"id": "a", "label": "A", "field": "x", "operator": "eq", "value": "1"}]
        ctx = make_ctx(branches)
        inputs = make_inputs({"x": "999"})
        result = handler.__wrapped__(ctx, inputs)
        assert result.routing_key == "default"

    def test_data_passed_through_unchanged(self):
        """Original inputs.data is passed through verbatim on NodeOutput.data."""
        original = {"status": "active", "score": 99, "nested": {"key": "val"}}
        branches = [{"id": "a", "label": "A", "field": "status", "operator": "eq", "value": "active"}]
        ctx = make_ctx(branches)
        inputs = make_inputs(original)
        result = handler.__wrapped__(ctx, inputs)
        assert result.data == original


# ---------------------------------------------------------------------------
# Tests: coercion edge cases
# ---------------------------------------------------------------------------


class TestCoercion:
    def test_string_type_coerces_int_field(self):
        branches = [{"id": "s", "label": "S", "field": "code", "operator": "eq", "value": "42", "value_type": "string"}]
        assert run(branches, {"code": 42}) == "branch_s"

    def test_boolean_type_truthy_coercion(self):
        branches = [{"id": "b", "label": "B", "field": "flag", "operator": "eq", "value": "true", "value_type": "boolean"}]
        assert run(branches, {"flag": True}) == "branch_b"

    def test_boolean_type_falsy_coercion(self):
        branches = [{"id": "b", "label": "B", "field": "flag", "operator": "eq", "value": "false", "value_type": "boolean"}]
        assert run(branches, {"flag": False}) == "branch_b"

    def test_number_type_coerces_string_field(self):
        # Field is "42.5" (string), value_type=number → both coerced to float
        branches = [{"id": "n", "label": "N", "field": "score", "operator": "eq", "value": 42.5, "value_type": "number"}]
        assert run(branches, {"score": "42.5"}) == "branch_n"

    def test_operator_error_no_match_no_crash(self):
        # Operator with completely incompatible types → no match, no exception
        branches = [{"id": "a", "label": "A", "field": "val", "operator": "gt", "value": "not-a-number", "value_type": "number"}]
        assert run(branches, {"val": "also-not-a-number"}) == "default"


class TestResolvePathArrays:
    """_resolve_path supports list indices (e.g. MediaInfo video[0].format)."""

    def test_indexes_into_array(self):
        assert _resolve_path({"a": [1, 2]}, "a.0") == 1
        assert _resolve_path({"a": [1, 2]}, "a.1") == 2

    def test_field_inside_array_element(self):
        data = {"video": [{"format": "AVC"}, {"format": "AAC"}]}
        assert _resolve_path(data, "video.0.format") == "AVC"

    def test_negative_index(self):
        assert _resolve_path({"a": [10, 20, 30]}, "a.-1") == 30

    def test_out_of_range_or_non_numeric_returns_none(self):
        assert _resolve_path({"a": [1, 2]}, "a.5") is None
        assert _resolve_path({"a": [1, 2]}, "a.x") is None

    def test_scalar_intermediate_returns_none(self):
        assert _resolve_path({"a": 5}, "a.b") is None

    def test_branch_routes_on_video_codec(self):
        # End-to-end: branch reads MediaInfo's video[0].format via the array path.
        branches = [
            {"id": "proxy", "label": "Proxy", "field": "video.0.format", "operator": "in", "value": ["AVC", "HEVC"]},
        ]
        assert run(branches, {"video": [{"format": "HEVC"}]}) == "branch_proxy"
        assert run(branches, {"video": [{"format": "ProRes"}]}) == "default"
