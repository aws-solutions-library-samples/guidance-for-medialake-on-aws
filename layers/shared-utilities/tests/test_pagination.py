"""Tests for pagination module — cursor encoding/decoding, signed cursors, param validation."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.exceptions import ValidationError
from shared_utilities.pagination import (
    calculate_offset,
    decode_cursor,
    decode_signed_cursor,
    encode_cursor,
    encode_signed_cursor,
    paginated_response_dict,
    parse_page_size,
    validate_pagination_params,
)

# Strategy for DynamoDB-like last evaluated keys
dynamo_key_st = st.fixed_dictionaries(
    {"PK": st.text(min_size=1, max_size=50), "SK": st.text(min_size=1, max_size=50)}
)


class TestEncodeDecode:
    """Test basic cursor encode/decode round-trip."""

    def test_encode_none_returns_none(self):
        assert encode_cursor(None) is None

    def test_decode_valid_cursor(self):
        key = {"PK": "TENANT#t-1", "SK": "METADATA"}
        token = encode_cursor(key)
        assert token is not None
        result = decode_cursor(token)
        assert result == key

    def test_decode_invalid_cursor_raises(self):
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            decode_cursor("not-valid-base64!!!")

    def test_decode_non_json_raises(self):
        import base64

        bad = base64.urlsafe_b64encode(b"not json").decode()
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            decode_cursor(bad)


class TestSignedCursor:
    """Test signed cursor encode/decode with HMAC verification."""

    def test_signed_round_trip(self):
        key = {"PK": "TENANT#t-1", "SK": "METADATA"}
        secret = "test-secret-123"
        token = encode_signed_cursor(key, secret=secret)
        assert token is not None
        result = decode_signed_cursor(token, secret=secret)
        assert result == key

    def test_signed_encode_none_returns_none(self):
        assert encode_signed_cursor(None) is None

    def test_signed_tampered_signature_raises(self):
        key = {"PK": "TENANT#t-1", "SK": "METADATA"}
        token = encode_signed_cursor(key, secret="secret-a")
        with pytest.raises(ValueError, match="signature verification failed"):
            decode_signed_cursor(token, secret="secret-b")

    def test_signed_invalid_token_raises(self):
        with pytest.raises(ValueError, match="Invalid signed cursor"):
            decode_signed_cursor("garbage-token", secret="test-secret-123")

    def test_signed_requires_secret_fail_closed(self, monkeypatch):
        # No explicit secret and no CURSOR_SECRET env => fail closed. Must not
        # fall back to a hardcoded default (that would allow cursor forgery).
        monkeypatch.delenv("CURSOR_SECRET", raising=False)
        key = {"PK": "TENANT#t-1", "SK": "METADATA"}
        with pytest.raises(RuntimeError, match="CURSOR_SECRET is not configured"):
            encode_signed_cursor(key)
        with pytest.raises(RuntimeError, match="CURSOR_SECRET is not configured"):
            decode_signed_cursor("anything")

    def test_signed_uses_env_var_fallback(self, monkeypatch):
        monkeypatch.setenv("CURSOR_SECRET", "env-secret")
        key = {"PK": "X", "SK": "Y"}
        token = encode_signed_cursor(key)
        result = decode_signed_cursor(token)
        assert result == key


class TestValidatePaginationParams:
    """Test pagination parameter validation."""

    def test_defaults(self):
        limit, cursor = validate_pagination_params()
        assert limit == 20
        assert cursor is None

    def test_clamps_limit_to_max(self):
        limit, _ = validate_pagination_params(limit=200, max_limit=100)
        assert limit == 100

    def test_limit_zero_uses_default(self):
        # limit=0 is falsy, so falls back to default_limit, then clamped to min 1
        limit, _ = validate_pagination_params(limit=0)
        assert limit == 20  # default_limit

    def test_negative_limit_clamps_to_1(self):
        # -5 is truthy, so max(-5, 1) = 1
        limit, _ = validate_pagination_params(limit=-5)
        assert limit == 1

    def test_strips_whitespace_cursor(self):
        _, cursor = validate_pagination_params(cursor="  abc  ")
        assert cursor == "abc"

    def test_empty_cursor_becomes_none(self):
        _, cursor = validate_pagination_params(cursor="   ")
        assert cursor is None


class TestParsePageSize:
    """Query page sizes are validated, never silently passed downstream."""

    def test_absent_returns_default(self):
        assert parse_page_size({}, "pageSize", default=20, maximum=100) == 20
        assert parse_page_size(None, "pageSize", default=20, maximum=100) == 20

    def test_empty_string_is_absent(self):
        assert parse_page_size({"pageSize": ""}, "pageSize", default=20, maximum=100) == 20

    def test_first_present_alias_wins(self):
        params = {"page_size": "7", "pageSize": "9"}
        assert parse_page_size(params, "pageSize", "page_size", default=20, maximum=100) == 9
        assert (
            parse_page_size({"page_size": "7"}, "pageSize", "page_size", default=20, maximum=100)
            == 7
        )

    def test_in_range_passes_through(self):
        assert parse_page_size({"limit": "42"}, "limit", default=20, maximum=100) == 42

    def test_above_maximum_is_clamped(self):
        assert parse_page_size({"limit": "5000"}, "limit", default=20, maximum=100) == 100

    @pytest.mark.parametrize("raw", ["0", "-1", "-5"])
    def test_zero_and_negative_are_400(self, raw):
        with pytest.raises(ValidationError) as exc:
            parse_page_size({"pageSize": raw}, "pageSize", default=20, maximum=100)
        assert exc.value.status_code == 400
        assert "pageSize" in str(exc.value)

    @pytest.mark.parametrize("raw", ["abc", "1.5", " ", "1e3"])
    def test_non_integer_is_400(self, raw):
        with pytest.raises(ValidationError) as exc:
            parse_page_size({"limit": raw}, "limit", default=20, maximum=100)
        assert exc.value.status_code == 400

    @given(st.integers(min_value=1, max_value=10_000))
    @settings(max_examples=100, deadline=None)
    def test_positive_integers_never_raise_and_stay_in_range(self, n):
        got = parse_page_size({"pageSize": str(n)}, "pageSize", default=20, maximum=100)
        assert 1 <= got <= 100
        assert got == min(n, 100)


class TestPaginatedResponseDict:
    """Test paginated_response_dict helper."""

    def test_basic_response(self):
        result = paginated_response_dict(items=[1, 2, 3])
        assert result["items"] == [1, 2, 3]
        assert result["has_more"] is False
        assert result["next_cursor"] is None

    def test_with_cursor(self):
        result = paginated_response_dict(items=[], next_cursor="abc")
        assert result["has_more"] is True
        assert result["next_cursor"] == "abc"

    def test_with_total_and_limit(self):
        result = paginated_response_dict(items=[], total=100, limit=20)
        assert result["total"] == 100
        assert result["limit"] == 20


class TestPaginatedResponseReExport:
    """Test that the paginated_response re-export delegates to api_helpers correctly."""

    def test_re_export_produces_nested_envelope(self):
        """The re-exported paginated_response() returns the new nested structure."""
        import json

        from shared_utilities.pagination import paginated_response

        resp = paginated_response(items=["x", "y"], next_cursor="tok", page_size=5)
        body = json.loads(resp.body)

        # items and pagination nested inside data
        assert body["data"]["items"] == ["x", "y"]
        assert body["data"]["pagination"]["nextCursor"] == "tok"
        assert body["data"]["pagination"]["hasMore"] is True
        assert body["data"]["pagination"]["pageSize"] == 5

        # no top-level pagination key
        assert "pagination" not in body

    def test_re_export_without_cursor(self):
        """Re-export with no cursor defaults hasMore to False."""
        import json

        from shared_utilities.pagination import paginated_response

        resp = paginated_response(items=[1, 2, 3])
        body = json.loads(resp.body)

        assert body["data"]["items"] == [1, 2, 3]
        assert body["data"]["pagination"]["hasMore"] is False
        assert body["data"]["pagination"]["nextCursor"] is None
        assert "pagination" not in body


class TestCalculateOffset:
    """Test offset calculation for offset-based pagination."""

    def test_page_1(self):
        assert calculate_offset(1, 20) == 0

    def test_page_3(self):
        assert calculate_offset(3, 10) == 20

    def test_page_0_clamps(self):
        assert calculate_offset(0, 10) == 0


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


class TestCursorRoundTripProperty:
    """Property: encode then decode is identity for any valid DynamoDB key."""

    @settings(max_examples=200)
    @given(key=dynamo_key_st)
    def test_cursor_round_trip(self, key: dict):
        """cursor round-trip property."""
        token = encode_cursor(key)
        assert token is not None
        decoded = decode_cursor(token)
        assert decoded == key

    @settings(max_examples=100)
    @given(key=dynamo_key_st, secret=st.text(min_size=1, max_size=50))
    def test_signed_cursor_round_trip(self, key: dict, secret: str):
        """Signed cursor round-trip preserves key data."""
        token = encode_signed_cursor(key, secret=secret)
        assert token is not None
        decoded = decode_signed_cursor(token, secret=secret)
        assert decoded == key
