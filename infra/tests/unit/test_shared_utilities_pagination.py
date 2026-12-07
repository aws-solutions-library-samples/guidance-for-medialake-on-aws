"""Tests for shared_utilities.pagination module.

Covers cursor encoding/decoding (plain and signed), paginated_response,
paginated_response_dict, validate_pagination_params, calculate_offset,
and property-based round-trip tests.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.pagination import (
    calculate_offset,
    decode_cursor,
    decode_signed_cursor,
    encode_cursor,
    encode_signed_cursor,
    paginated_response,
    paginated_response_dict,
    validate_pagination_params,
)
from shared_utilities.request_context import clear_request_context

# ---------------------------------------------------------------------------
# Strategies for property-based tests
# ---------------------------------------------------------------------------

# DynamoDB-like key dicts
dynamo_key_strategy = st.fixed_dictionaries(
    {
        "PK": st.text(min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789#-_"),
        "SK": st.text(min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789#-_"),
    }
)

# Extended key with optional GSI keys
dynamo_key_extended_strategy = st.fixed_dictionaries(
    {
        "PK": st.text(min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz0123456789"),
        "SK": st.text(min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz0123456789"),
    },
    optional={
        "GSI1PK": st.text(min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz0123456789"),
        "GSI1SK": st.text(min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz0123456789"),
    },
)


# ---------------------------------------------------------------------------
# Tests: encode_cursor / decode_cursor (plain)
# ---------------------------------------------------------------------------


class TestPlainCursor:
    """Test plain (unsigned) cursor encoding and decoding."""

    def test_encode_none_returns_none(self) -> None:
        """Encoding None returns None."""
        assert encode_cursor(None) is None

    def test_encode_returns_string(self) -> None:
        """Encoding a dict returns a base64 string."""
        result = encode_cursor({"PK": "TENANT#t1", "SK": "ASSET#a1"})
        assert isinstance(result, str)
        assert len(result) > 0

    def test_decode_round_trip(self) -> None:
        """Decoded cursor matches the original key dict."""
        key = {"PK": "TENANT#t1", "SK": "ASSET#a1"}
        cursor = encode_cursor(key)
        decoded = decode_cursor(cursor)
        assert decoded == key

    def test_decode_invalid_cursor_raises(self) -> None:
        """Invalid cursor raises ValueError."""
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            decode_cursor("not-valid-base64!!!")

    def test_decode_non_json_raises(self) -> None:
        """Base64-encoded non-JSON raises ValueError."""
        import base64

        bad_cursor = base64.urlsafe_b64encode(b"not json").decode()
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            decode_cursor(bad_cursor)

    @settings(max_examples=100)
    @given(key=dynamo_key_strategy)
    def test_property_round_trip(self, key: dict) -> None:
        """Property: decode(encode(key)) == key for any DynamoDB key."""
        cursor = encode_cursor(key)
        assert cursor is not None
        decoded = decode_cursor(cursor)
        assert decoded == key

    @settings(max_examples=50)
    @given(key=dynamo_key_extended_strategy)
    def test_property_round_trip_extended(self, key: dict) -> None:
        """Property: Round-trip works for keys with optional GSI fields."""
        cursor = encode_cursor(key)
        assert cursor is not None
        decoded = decode_cursor(cursor)
        assert decoded == key

    def test_encode_sorts_keys_deterministically(self) -> None:
        """Same data with different key order produces same cursor."""
        key1 = {"PK": "a", "SK": "b"}
        key2 = {"SK": "b", "PK": "a"}
        assert encode_cursor(key1) == encode_cursor(key2)


# ---------------------------------------------------------------------------
# Tests: encode_signed_cursor / decode_signed_cursor
# ---------------------------------------------------------------------------


class TestSignedCursor:
    """Test HMAC-signed cursor encoding and decoding."""

    SECRET = "test-secret-key"

    def test_encode_none_returns_none(self) -> None:
        """Encoding None returns None."""
        assert encode_signed_cursor(None, secret=self.SECRET) is None

    def test_signed_round_trip(self) -> None:
        """Signed cursor can be decoded back with same secret."""
        key = {"PK": "TENANT#t1", "SK": "ASSET#a1"}
        cursor = encode_signed_cursor(key, secret=self.SECRET)
        decoded = decode_signed_cursor(cursor, secret=self.SECRET)
        assert decoded == key

    def test_tampered_cursor_fails(self) -> None:
        """Tampered cursor fails signature verification."""
        key = {"PK": "TENANT#t1", "SK": "ASSET#a1"}
        cursor = encode_signed_cursor(key, secret=self.SECRET)
        # Tamper with the cursor
        tampered = cursor[:-1] + ("A" if cursor[-1] != "A" else "B")
        with pytest.raises(ValueError):
            decode_signed_cursor(tampered, secret=self.SECRET)

    def test_wrong_secret_fails(self) -> None:
        """Decoding with wrong secret fails."""
        key = {"PK": "test"}
        cursor = encode_signed_cursor(key, secret="secret-1")
        with pytest.raises(ValueError):
            decode_signed_cursor(cursor, secret="secret-2")

    def test_invalid_format_raises(self) -> None:
        """Completely invalid token raises ValueError."""
        with pytest.raises(ValueError, match="Invalid signed cursor"):
            decode_signed_cursor("garbage!!!", secret=self.SECRET)

    @settings(max_examples=50)
    @given(key=dynamo_key_strategy)
    def test_property_signed_round_trip(self, key: dict) -> None:
        """Property: Signed cursor round-trips correctly."""
        cursor = encode_signed_cursor(key, secret=self.SECRET)
        assert cursor is not None
        decoded = decode_signed_cursor(cursor, secret=self.SECRET)
        assert decoded == key


# ---------------------------------------------------------------------------
# Tests: paginated_response
# ---------------------------------------------------------------------------


class TestPaginatedResponse:
    """Test paginated_response from pagination module."""

    def setup_method(self) -> None:
        clear_request_context()

    def teardown_method(self) -> None:
        clear_request_context()

    def test_returns_response_object(self) -> None:
        """Returns a Powertools Response object."""
        from aws_lambda_powertools.event_handler import Response

        resp = paginated_response([{"id": "1"}], next_cursor="abc", page_size=10)
        assert isinstance(resp, Response)

    def test_envelope_structure(self) -> None:
        """Response body matches the standard paginated envelope."""
        resp = paginated_response(
            [{"id": "1"}, {"id": "2"}],
            next_cursor="next-abc",
            page_size=20,
        )
        body = json.loads(resp.body)
        assert body["data"]["items"] == [{"id": "1"}, {"id": "2"}]
        assert len(body["data"]["items"]) == 2
        assert body["data"]["pagination"]["nextCursor"] == "next-abc"
        assert body["data"]["pagination"]["hasMore"] is True
        assert body["data"]["pagination"]["pageSize"] == 20

    def test_no_more_pages(self) -> None:
        """Null cursor indicates no more pages."""
        resp = paginated_response([], next_cursor=None, page_size=20)
        body = json.loads(resp.body)
        assert body["data"]["pagination"]["nextCursor"] is None
        assert body["data"]["pagination"]["hasMore"] is False


# ---------------------------------------------------------------------------
# Tests: paginated_response_dict
# ---------------------------------------------------------------------------


class TestPaginatedResponseDict:
    """Test paginated_response_dict helper."""

    def test_basic_structure(self) -> None:
        """Returns dict with items, next_cursor, has_more."""
        result = paginated_response_dict(
            items=[{"id": "1"}],
            next_cursor="abc",
        )
        assert result["items"] == [{"id": "1"}]
        assert result["next_cursor"] == "abc"
        assert result["has_more"] is True

    def test_no_cursor_means_no_more(self) -> None:
        """has_more is False when next_cursor is None."""
        result = paginated_response_dict(items=[], next_cursor=None)
        assert result["has_more"] is False
        assert result["next_cursor"] is None

    def test_optional_total_and_limit(self) -> None:
        """Optional total and limit fields are included when provided."""
        result = paginated_response_dict(items=[], next_cursor=None, total=42, limit=20)
        assert result["total"] == 42
        assert result["limit"] == 20

    def test_total_and_limit_omitted_when_none(self) -> None:
        """total and limit are not in result when None."""
        result = paginated_response_dict(items=[], next_cursor=None)
        assert "total" not in result
        assert "limit" not in result


# ---------------------------------------------------------------------------
# Tests: validate_pagination_params
# ---------------------------------------------------------------------------


class TestValidatePaginationParams:
    """Test validate_pagination_params."""

    def test_defaults(self) -> None:
        """Returns defaults when no params provided."""
        limit, cursor = validate_pagination_params()
        assert limit == 20
        assert cursor is None

    def test_custom_limit(self) -> None:
        """Respects custom limit."""
        limit, _ = validate_pagination_params(limit=50)
        assert limit == 50

    def test_limit_clamped_to_max(self) -> None:
        """Limit is clamped to max_limit."""
        limit, _ = validate_pagination_params(limit=200, max_limit=100)
        assert limit == 100

    def test_zero_limit_uses_default(self) -> None:
        """Zero limit is falsy so uses default_limit."""
        limit, _ = validate_pagination_params(limit=0)
        assert limit == 20

    def test_negative_limit_clamped_to_one(self) -> None:
        """Negative limit is clamped to 1 by max(..., 1)."""
        limit, _ = validate_pagination_params(limit=-5)
        assert limit == 1

    def test_cursor_passed_through(self) -> None:
        """Non-empty cursor is passed through."""
        _, cursor = validate_pagination_params(cursor="abc123")
        assert cursor == "abc123"

    def test_empty_cursor_becomes_none(self) -> None:
        """Empty string cursor becomes None."""
        _, cursor = validate_pagination_params(cursor="")
        assert cursor is None

    def test_whitespace_cursor_becomes_none(self) -> None:
        """Whitespace-only cursor becomes None."""
        _, cursor = validate_pagination_params(cursor="   ")
        assert cursor is None

    def test_none_cursor(self) -> None:
        """None cursor stays None."""
        _, cursor = validate_pagination_params(cursor=None)
        assert cursor is None


# ---------------------------------------------------------------------------
# Tests: calculate_offset
# ---------------------------------------------------------------------------


class TestCalculateOffset:
    """Test calculate_offset for offset-based pagination."""

    def test_first_page(self) -> None:
        """Page 1 has offset 0."""
        assert calculate_offset(page=1, page_size=20) == 0

    def test_second_page(self) -> None:
        """Page 2 offset is page_size."""
        assert calculate_offset(page=2, page_size=20) == 20

    def test_large_page(self) -> None:
        """Larger page numbers calculate correctly."""
        assert calculate_offset(page=5, page_size=10) == 40

    def test_zero_page_returns_zero(self) -> None:
        """Page 0 returns offset 0 (clamped)."""
        assert calculate_offset(page=0, page_size=20) == 0

    def test_negative_page_returns_zero(self) -> None:
        """Negative page returns offset 0 (clamped)."""
        assert calculate_offset(page=-1, page_size=20) == 0

    @settings(max_examples=50)
    @given(
        page=st.integers(min_value=1, max_value=1000),
        page_size=st.integers(min_value=1, max_value=100),
    )
    def test_property_offset_non_negative(self, page: int, page_size: int) -> None:
        """Property: Offset is always non-negative for valid pages."""
        offset = calculate_offset(page=page, page_size=page_size)
        assert offset >= 0

    @settings(max_examples=50)
    @given(
        page=st.integers(min_value=1, max_value=1000),
        page_size=st.integers(min_value=1, max_value=100),
    )
    def test_property_offset_formula(self, page: int, page_size: int) -> None:
        """Property: Offset equals (page - 1) * page_size."""
        offset = calculate_offset(page=page, page_size=page_size)
        assert offset == (page - 1) * page_size
