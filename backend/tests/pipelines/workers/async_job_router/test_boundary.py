"""Tests for boundary validation of external async results."""

from __future__ import annotations

import json

from pipelines.workers.async_job_router.boundary import (
    MAX_EXTERNAL_RESULT_BYTES,
    BoundaryValidationResult,
    validate_external_result,
)


class TestValidateExternalResult:
    def test_valid_object_passes(self):
        result = validate_external_result({"transcript_uri": "s3://b/k", "score": 0.9})
        assert result.is_valid
        assert result.result == {"transcript_uri": "s3://b/k", "score": 0.9}
        assert result.stripped_keys == []

    def test_json_string_is_parsed(self):
        result = validate_external_result(json.dumps({"a": 1}))
        assert result.is_valid
        assert result.result == {"a": 1}

    def test_non_object_rejected(self):
        for raw in ([1, 2], "not json {", 42, None, True):
            result = validate_external_result(raw)
            assert not result.is_valid, raw
            assert result.reason

    def test_oversize_rejected(self):
        big = {"blob": "x" * (MAX_EXTERNAL_RESULT_BYTES + 1)}
        result = validate_external_result(big)
        assert not result.is_valid
        assert "cap" in result.reason

    def test_reserved_envelope_keys_stripped_and_flagged(self):
        raw = {
            "taskToken": "spoofed",
            "payload_uri": "s3://evil",
            "context": {"tenant_id": "other"},
            "legit_field": "kept",
        }
        result = validate_external_result(raw)
        assert result.is_valid
        assert result.result == {"legit_field": "kept"}
        assert sorted(result.stripped_keys) == ["context", "payload_uri", "taskToken"]

    def test_empty_object_is_valid(self):
        result = validate_external_result({})
        assert result.is_valid
        assert result.result == {}

    def test_result_type(self):
        assert isinstance(validate_external_result({}), BoundaryValidationResult)
