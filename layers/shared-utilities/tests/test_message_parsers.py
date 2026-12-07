"""Tests for message_parsers module — SQS and EventBridge payload parsing."""

from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError
from shared_utilities.message_parsers import parse_eventbridge_detail, parse_sqs_messages

# ---------------------------------------------------------------------------
# Test model
# ---------------------------------------------------------------------------


class SampleMessage(BaseModel):
    name: str
    value: int


# ---------------------------------------------------------------------------
# parse_sqs_messages
# ---------------------------------------------------------------------------


class TestParseSqsMessages:
    """Test SQS message parsing."""

    def test_parses_valid_records(self):
        event = {
            "Records": [
                {"body": json.dumps({"name": "a", "value": 1})},
                {"body": json.dumps({"name": "b", "value": 2})},
            ]
        }
        results = parse_sqs_messages(event, SampleMessage)
        assert len(results) == 2
        assert results[0].name == "a"
        assert results[1].value == 2

    def test_skips_invalid_records(self):
        """Invalid records are skipped, not raised."""
        event = {
            "Records": [
                {"body": json.dumps({"name": "ok", "value": 1})},
                {"body": json.dumps({"bad_field": "nope"})},  # missing required fields
                {"body": json.dumps({"name": "also_ok", "value": 3})},
            ]
        }
        results = parse_sqs_messages(event, SampleMessage)
        assert len(results) == 2
        assert results[0].name == "ok"
        assert results[1].name == "also_ok"

    def test_skips_malformed_json(self):
        event = {"Records": [{"body": "not-json{{{"}]}
        results = parse_sqs_messages(event, SampleMessage)
        assert len(results) == 0

    def test_empty_records(self):
        event = {"Records": []}
        results = parse_sqs_messages(event, SampleMessage)
        assert results == []

    def test_missing_records_key(self):
        event = {}
        results = parse_sqs_messages(event, SampleMessage)
        assert results == []

    def test_body_as_dict_not_string(self):
        """Body can be a dict (already parsed)."""
        event = {"Records": [{"body": {"name": "direct", "value": 99}}]}
        results = parse_sqs_messages(event, SampleMessage)
        assert len(results) == 1
        assert results[0].name == "direct"


# ---------------------------------------------------------------------------
# parse_eventbridge_detail
# ---------------------------------------------------------------------------


class TestParseEventbridgeDetail:
    """Test EventBridge detail parsing."""

    def test_parses_valid_detail(self):
        event = {"detail": {"name": "eb-event", "value": 42}}
        result = parse_eventbridge_detail(event, SampleMessage)
        assert result.name == "eb-event"
        assert result.value == 42

    def test_parses_string_detail(self):
        event = {"detail": json.dumps({"name": "str-detail", "value": 7})}
        result = parse_eventbridge_detail(event, SampleMessage)
        assert result.name == "str-detail"

    def test_raises_on_missing_detail_key(self):
        with pytest.raises(KeyError):
            parse_eventbridge_detail({}, SampleMessage)

    def test_raises_on_invalid_detail(self):
        event = {"detail": {"wrong_field": "nope"}}
        with pytest.raises(ValidationError):
            parse_eventbridge_detail(event, SampleMessage)


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


class TestSqsParseOutputBoundedProperty:
    """SQS parse output length ≤ input records length."""

    @settings(max_examples=200)
    @given(
        valid_count=st.integers(min_value=0, max_value=10),
        invalid_count=st.integers(min_value=0, max_value=10),
    )
    def test_output_length_bounded_by_input(self, valid_count: int, invalid_count: int):
        """len(parse_sqs_messages(event, Model)) ≤ len(event['Records'])."""
        records = []
        for i in range(valid_count):
            records.append({"body": json.dumps({"name": f"item-{i}", "value": i})})
        for _ in range(invalid_count):
            records.append({"body": json.dumps({"bad": "data"})})

        event = {"Records": records}
        results = parse_sqs_messages(event, SampleMessage)
        assert len(results) <= len(records)
        assert len(results) == valid_count
