"""The rule document validator: every operator, the limits, and every rejection."""

from __future__ import annotations

import copy

import pytest
from domain.rule_document import (
    MAX_DEPTH,
    MAX_IN_VALUES,
    MAX_LEAF_CLAUSES,
    FieldType,
    GroupClause,
    GroupOp,
    LeafClause,
    LeafOp,
    RuleDocumentError,
    RuleField,
    RuleFieldCatalog,
    RuleTarget,
    ViolationCode,
    validate_rule_document,
)

CATALOG = RuleFieldCatalog(
    target=RuleTarget.ASSET,
    fields={
        f.field_id: f
        for f in (
            RuleField("media_type", "media_type", FieldType.KEYWORD),
            RuleField("tags", "tags.keyword", FieldType.KEYWORD),
            RuleField("hold_count", "hold_count", FieldType.INTEGER),
            RuleField("frame_rate", "metadata.video.frame_rate", FieldType.FLOAT),
            RuleField("created_at", "created_at", FieldType.DATE),
            RuleField("audio_dialogue", "audio_dialogue", FieldType.BOOLEAN),
        )
    },
)


def _doc(match, **over):
    return {"schemaVersion": 1, "target": "asset", "match": match, **over}


def _in(field="media_type", value=("video",)):
    return {"field": field, "op": "in", "value": list(value)}


def _codes(raw) -> set[ViolationCode]:
    with pytest.raises(RuleDocumentError) as exc:
        validate_rule_document(raw, CATALOG)
    return {v.code for v in exc.value.violations}


def _nest(depth: int) -> dict:
    """A tree whose longest path has exactly ``depth`` nodes (the leaf included)."""
    node = _in()
    for _ in range(depth - 1):
        node = {"op": "and", "clauses": [node]}
    return node


# ---------------------------------------------------------------- accepted shapes


def test_the_design_example_is_valid():
    raw = _doc(
        {
            "op": "and",
            "clauses": [
                _in(value=("video", "audio")),
                {"op": "not", "clause": _in("tags", ("draft",))},
                {"field": "created_at", "op": "range", "gte": "2026-01-01"},
            ],
        }
    )
    doc = validate_rule_document(raw, CATALOG)
    assert doc.target is RuleTarget.ASSET
    assert isinstance(doc.match, GroupClause) and doc.match.op is GroupOp.AND
    assert [type(c) for c in doc.match.clauses] == [LeafClause, GroupClause, LeafClause]


def test_a_bare_leaf_is_a_valid_match():
    assert isinstance(validate_rule_document(_doc(_in()), CATALOG).match, LeafClause)


def test_validation_does_not_mutate_the_input():
    raw = _doc({"op": "or", "clauses": [_in(), _in("tags", ("a", "a"))]})
    before = copy.deepcopy(raw)
    validate_rule_document(raw, CATALOG)
    assert raw == before


def test_in_values_are_deduplicated_in_order():
    leaf = validate_rule_document(_doc(_in(value=("b", "a", "b"))), CATALOG).match
    assert leaf.values == ("b", "a")


@pytest.mark.parametrize(
    ("clause", "op"),
    [
        (_in(), LeafOp.IN),
        ({"field": "hold_count", "op": "in", "value": [1, 2]}, LeafOp.IN),
        ({"field": "audio_dialogue", "op": "in", "value": [True]}, LeafOp.IN),
        ({"field": "hold_count", "op": "range", "gt": 0, "lt": 10}, LeafOp.RANGE),
        ({"field": "frame_rate", "op": "range", "gte": 23.97}, LeafOp.RANGE),
        ({"field": "created_at", "op": "range", "lte": "2026-12-31T23:59:59Z"}, LeafOp.RANGE),
        ({"field": "created_at", "op": "range", "gte": "2026-01-01T00:00:00+02:00"}, LeafOp.RANGE),
        ({"field": "created_at", "op": "exists"}, LeafOp.EXISTS),
        ({"field": "tags", "op": "exists"}, LeafOp.EXISTS),
    ],
)
def test_every_operator_validates_on_a_field_that_supports_it(clause, op):
    assert validate_rule_document(_doc(clause), CATALOG).match.op is op


@pytest.mark.parametrize("op", ["and", "or"])
def test_group_operators(op):
    doc = validate_rule_document(_doc({"op": op, "clauses": [_in(), _in("tags")]}), CATALOG)
    assert doc.match.op is GroupOp(op)
    assert len(doc.match.clauses) == 2


def test_not_wraps_one_clause():
    doc = validate_rule_document(_doc({"op": "not", "clause": _in()}), CATALOG)
    assert doc.match.op is GroupOp.NOT
    assert len(doc.match.clauses) == 1


# ---------------------------------------------------------------- limits


def test_depth_at_the_limit_is_accepted():
    validate_rule_document(_doc(_nest(MAX_DEPTH)), CATALOG)


def test_depth_over_the_limit_is_rejected_at_the_first_node_past_it():
    with pytest.raises(RuleDocumentError) as exc:
        validate_rule_document(_doc(_nest(MAX_DEPTH + 1)), CATALOG)
    (violation,) = exc.value.violations
    assert violation.code is ViolationCode.MAX_DEPTH_EXCEEDED
    assert violation.path.count(".clauses[0]") == MAX_DEPTH


def test_not_counts_towards_depth():
    node = _in()
    for _ in range(MAX_DEPTH):
        node = {"op": "not", "clause": node}
    assert ViolationCode.MAX_DEPTH_EXCEEDED in _codes(_doc(node))


def test_twenty_leaf_clauses_are_accepted():
    clauses = [_in(value=(f"v{i}",)) for i in range(MAX_LEAF_CLAUSES)]
    validate_rule_document(_doc({"op": "or", "clauses": clauses}), CATALOG)


def test_twenty_one_leaf_clauses_are_rejected_once():
    clauses = [_in(value=(f"v{i}",)) for i in range(MAX_LEAF_CLAUSES + 5)]
    with pytest.raises(RuleDocumentError) as exc:
        validate_rule_document(_doc({"op": "or", "clauses": clauses}), CATALOG)
    assert [v.code for v in exc.value.violations] == [ViolationCode.TOO_MANY_CLAUSES]


def test_leaf_limit_counts_leaves_across_groups():
    half = [_in(value=(f"v{i}",)) for i in range(11)]
    match = {
        "op": "and",
        "clauses": [{"op": "or", "clauses": half}, {"op": "not", "clause": _in()}] + half[:9],
    }
    assert ViolationCode.TOO_MANY_CLAUSES in _codes(_doc(match))


def test_too_many_in_values_is_rejected():
    values = [f"v{i}" for i in range(MAX_IN_VALUES + 1)]
    assert _codes(_doc(_in(value=values))) == {ViolationCode.INVALID_VALUE}


# ---------------------------------------------------------------- envelope


@pytest.mark.parametrize("raw", [None, [], "rule", 3])
def test_a_non_object_document_is_malformed(raw):
    assert _codes(raw) == {ViolationCode.MALFORMED}


@pytest.mark.parametrize("version", [0, 2, "1", True, None])
def test_only_schema_version_one_is_accepted(version):
    assert _codes(_doc(_in(), schemaVersion=version)) == {ViolationCode.UNSUPPORTED_SCHEMA_VERSION}


def test_a_missing_schema_version_is_rejected():
    raw = _doc(_in())
    del raw["schemaVersion"]
    assert _codes(raw) == {ViolationCode.UNSUPPORTED_SCHEMA_VERSION}


@pytest.mark.parametrize("target", ["entity", "segment", None, 1])
def test_a_target_other_than_the_catalog_target_is_rejected(target):
    assert _codes(_doc(_in(), target=target)) == {ViolationCode.TARGET_MISMATCH}


def test_a_missing_match_is_malformed():
    raw = _doc(_in())
    del raw["match"]
    assert _codes(raw) == {ViolationCode.MALFORMED}


def test_unknown_top_level_keys_are_rejected():
    assert _codes(_doc(_in(), extra=1)) == {ViolationCode.MALFORMED}


# ---------------------------------------------------------------- fields and operators


@pytest.mark.parametrize(
    "field",
    [
        "representations",  # nested: not in the catalog
        "external_ids",
        "tenant_id",
        "access.project_ids",
        "tags.keyword",  # the physical path is not a logical field id
        "nope",
    ],
)
def test_a_field_outside_the_catalog_is_rejected(field):
    assert _codes(_doc(_in(field))) == {ViolationCode.UNKNOWN_FIELD}


@pytest.mark.parametrize(
    "clause",
    [
        {"field": "media_type", "op": "range", "gte": "a"},
        {"field": "created_at", "op": "in", "value": ["2026-01-01"]},
        {"field": "frame_rate", "op": "in", "value": [24.0]},
        {"field": "audio_dialogue", "op": "range", "gte": True},
        {"field": "hold_count", "op": "range", "gte": 1, "value": [1]},
    ],
)
def test_an_operator_the_field_type_does_not_support_is_rejected(clause):
    codes = _codes(_doc(clause))
    assert codes & {ViolationCode.UNSUPPORTED_OPERATOR, ViolationCode.MALFORMED}


def test_unsupported_operator_names_the_allowed_ones():
    with pytest.raises(RuleDocumentError) as exc:
        validate_rule_document(_doc({"field": "media_type", "op": "range", "gte": "a"}), CATALOG)
    (violation,) = exc.value.violations
    assert violation.code is ViolationCode.UNSUPPORTED_OPERATOR
    assert "exists" in violation.message and "in" in violation.message
    assert violation.path == "$.match.op"


@pytest.mark.parametrize("op", ["eq", "like", "IN", None, 3, ""])
def test_an_unknown_operator_is_malformed(op):
    assert _codes(_doc({"field": "media_type", "op": op, "value": ["a"]})) == {
        ViolationCode.MALFORMED
    }


# ---------------------------------------------------------------- malformed shapes


@pytest.mark.parametrize(
    "match",
    [
        "video",
        ["a"],
        {"op": "and"},
        {"op": "and", "clauses": []},
        {"op": "and", "clauses": "x"},
        {"op": "and", "clauses": [_in()], "clause": _in()},
        {"op": "or", "clauses": [3]},
        {"op": "not"},
        {"op": "not", "clause": [_in()]},
        {"op": "not", "clauses": [_in()]},
        {"op": "not", "clause": _in(), "extra": 1},
        {"op": "in", "value": ["a"]},
        {"op": "in", "field": "", "value": ["a"]},
        {"op": "in", "field": 3, "value": ["a"]},
        {"field": "media_type", "op": "exists", "value": ["a"]},
        {"field": "media_type", "op": "in", "value": ["a"], "gte": 1},
        {"field": "hold_count", "op": "range"},
        {"field": "hold_count", "op": "range", "gt": 1, "gte": 1},
        {"field": "hold_count", "op": "range", "lt": 1, "lte": 1},
        {"field": "hold_count", "op": "range", "gte": 1, "between": 3},
    ],
)
def test_malformed_clauses_are_rejected(match):
    assert ViolationCode.MALFORMED in _codes(_doc(match))


def test_a_group_with_a_bad_child_is_rejected_whole():
    match = {"op": "and", "clauses": [_in(), _in("nope")]}
    with pytest.raises(RuleDocumentError) as exc:
        validate_rule_document(_doc(match), CATALOG)
    assert [v.path for v in exc.value.violations] == ["$.match.clauses[1].field"]


def test_all_violations_are_reported():
    match = {"op": "and", "clauses": [_in("nope"), {"field": "media_type", "op": "range", "gt": 1}]}
    assert len(_violations(_doc(match, schemaVersion=2))) == 3


def _violations(raw):
    with pytest.raises(RuleDocumentError) as exc:
        validate_rule_document(raw, CATALOG)
    return exc.value.violations


# ---------------------------------------------------------------- values


@pytest.mark.parametrize(
    "clause",
    [
        _in(value=()),
        {"field": "media_type", "op": "in", "value": "video"},
        {"field": "media_type", "op": "in"},
        _in(value=("",)),
        _in(value=(3,)),
        _in(value=("x" * 257,)),
        {"field": "hold_count", "op": "in", "value": [1.5]},
        {"field": "hold_count", "op": "in", "value": [True]},
        {"field": "hold_count", "op": "in", "value": ["1"]},
        {"field": "audio_dialogue", "op": "in", "value": ["true"]},
        {"field": "hold_count", "op": "range", "gte": "1"},
        {"field": "frame_rate", "op": "range", "gte": float("nan")},
        {"field": "frame_rate", "op": "range", "lte": float("inf")},
        {"field": "hold_count", "op": "range", "gte": 5, "lte": 1},
        {"field": "hold_count", "op": "range", "gt": 5, "lte": 5},
        {"field": "hold_count", "op": "range", "gte": 5, "lt": 5},
    ],
)
def test_invalid_values_are_rejected(clause):
    assert ViolationCode.INVALID_VALUE in _codes(_doc(clause))


def test_an_equal_inclusive_range_is_a_valid_point():
    validate_rule_document(
        _doc({"field": "hold_count", "op": "range", "gte": 5, "lte": 5}), CATALOG
    )


@pytest.mark.parametrize(
    "value",
    [
        "now",
        "now-7d",
        "now/d",
        "2026-01-01||+1M",
        "2026-13-01",
        "2026-02-30",
        "2026-01-01T00:00:00",  # no offset: ambiguous between UTC and local
        "01/02/2026",
        "1767225600000",
        1767225600000,
        "",
        None,
    ],
)
def test_dates_must_be_absolute_and_unambiguous(value):
    clause = {"field": "created_at", "op": "range", "gte": value}
    assert _codes(_doc(clause)) == {ViolationCode.INVALID_VALUE}


def test_date_bounds_are_compared_as_instants():
    clause = {
        "field": "created_at",
        "op": "range",
        "gte": "2026-01-01T02:00:00+02:00",
        "lte": "2026-01-01T00:00:00Z",
    }
    validate_rule_document(_doc(clause), CATALOG)  # the same instant, inclusive on both ends
    clause["lte"] = "2025-12-31T23:59:59Z"
    assert _codes(_doc(clause)) == {ViolationCode.INVALID_VALUE}
