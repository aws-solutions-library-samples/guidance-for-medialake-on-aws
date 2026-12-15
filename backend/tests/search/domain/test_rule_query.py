"""Compiling a validated rule into a query body: every operator and nesting."""

from __future__ import annotations

import json

from domain.rule_document import (
    FieldType,
    RuleField,
    RuleFieldCatalog,
    RuleTarget,
    validate_rule_document,
)
from domain.rule_query import compile_rule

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


def _compile(match: dict) -> dict:
    raw = {"schemaVersion": 1, "target": "asset", "match": match}
    return compile_rule(validate_rule_document(raw, CATALOG))


def test_one_value_is_a_term():
    assert _compile({"field": "media_type", "op": "in", "value": ["video"]}) == {
        "term": {"media_type": "video"}
    }


def test_several_values_are_terms():
    assert _compile({"field": "media_type", "op": "in", "value": ["video", "audio"]}) == {
        "terms": {"media_type": ["video", "audio"]}
    }


def test_a_text_field_targets_its_keyword_subfield():
    assert _compile({"field": "tags", "op": "in", "value": ["draft"]}) == {
        "term": {"tags.keyword": "draft"}
    }


def test_numeric_and_boolean_values_keep_their_type():
    assert _compile({"field": "hold_count", "op": "in", "value": [1, 2]}) == {
        "terms": {"hold_count": [1, 2]}
    }
    assert _compile({"field": "audio_dialogue", "op": "in", "value": [True]}) == {
        "term": {"audio_dialogue": True}
    }


def test_numeric_range_carries_only_the_bounds_given():
    assert _compile({"field": "hold_count", "op": "range", "gt": 1, "lte": 9}) == {
        "range": {"hold_count": {"gt": 1, "lte": 9}}
    }
    assert _compile({"field": "frame_rate", "op": "range", "gte": 23.97}) == {
        "range": {"metadata.video.frame_rate": {"gte": 23.97}}
    }


def test_date_range_pins_a_strict_format():
    assert _compile({"field": "created_at", "op": "range", "gte": "2026-01-01"}) == {
        "range": {"created_at": {"gte": "2026-01-01", "format": "strict_date_optional_time"}}
    }


def test_exists():
    assert _compile({"field": "tags", "op": "exists"}) == {"exists": {"field": "tags.keyword"}}


def test_and_is_a_filter_bool():
    body = _compile(
        {
            "op": "and",
            "clauses": [
                {"field": "media_type", "op": "in", "value": ["video"]},
                {"field": "tags", "op": "exists"},
            ],
        }
    )
    assert body == {
        "bool": {
            "filter": [{"term": {"media_type": "video"}}, {"exists": {"field": "tags.keyword"}}]
        }
    }


def test_or_requires_one_should():
    body = _compile(
        {
            "op": "or",
            "clauses": [
                {"field": "media_type", "op": "in", "value": ["video"]},
                {"field": "media_type", "op": "in", "value": ["audio"]},
            ],
        }
    )
    assert body == {
        "bool": {
            "should": [{"term": {"media_type": "video"}}, {"term": {"media_type": "audio"}}],
            "minimum_should_match": 1,
        }
    }


def test_not_is_must_not():
    body = _compile({"op": "not", "clause": {"field": "tags", "op": "in", "value": ["draft"]}})
    assert body == {"bool": {"must_not": [{"term": {"tags.keyword": "draft"}}]}}


def test_nesting_composes_and_the_design_example_compiles():
    body = _compile(
        {
            "op": "and",
            "clauses": [
                {"field": "media_type", "op": "in", "value": ["video", "audio"]},
                {
                    "op": "or",
                    "clauses": [
                        {"op": "not", "clause": {"field": "tags", "op": "in", "value": ["draft"]}},
                        {"field": "hold_count", "op": "range", "gte": 1},
                    ],
                },
                {"field": "created_at", "op": "range", "gte": "2026-01-01"},
            ],
        }
    )
    assert body == {
        "bool": {
            "filter": [
                {"terms": {"media_type": ["video", "audio"]}},
                {
                    "bool": {
                        "should": [
                            {"bool": {"must_not": [{"term": {"tags.keyword": "draft"}}]}},
                            {"range": {"hold_count": {"gte": 1}}},
                        ],
                        "minimum_should_match": 1,
                    }
                },
                {
                    "range": {
                        "created_at": {"gte": "2026-01-01", "format": "strict_date_optional_time"}
                    }
                },
            ]
        }
    }


def test_compilation_is_deterministic_and_json_serialisable():
    match = {
        "op": "or",
        "clauses": [
            {"field": "media_type", "op": "in", "value": ["b", "a", "b"]},
            {"field": "created_at", "op": "range", "lt": "2026-06-01T00:00:00Z"},
        ],
    }
    first, second = _compile(match), _compile(match)
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first["bool"]["should"][0] == {"terms": {"media_type": ["b", "a"]}}
