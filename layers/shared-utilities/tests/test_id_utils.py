"""Tests for id_utils module — ID generation, UUID validation, sortable ordering."""

from __future__ import annotations

import re
import uuid

import pytest
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.id_utils import (
    is_valid_uuid,
    new_id,
    new_prefixed_id,
    new_short_id,
    new_sortable_id,
    validate_uuid,
)


class TestNewId:
    """Test new_id() UUID4 generation."""

    def test_returns_valid_uuid(self):
        result = new_id()
        assert uuid.UUID(result).version == 4

    def test_unique_ids(self):
        ids = {new_id() for _ in range(100)}
        assert len(ids) == 100


class TestNewShortId:
    """Test new_short_id() hex generation."""

    def test_default_length(self):
        result = new_short_id()
        assert len(result) == 8
        assert all(c in "0123456789abcdef" for c in result)

    def test_custom_length(self):
        result = new_short_id(length=12)
        assert len(result) == 12

    def test_unique_short_ids(self):
        ids = {new_short_id() for _ in range(100)}
        assert len(ids) == 100


class TestNewPrefixedId:
    """Test new_prefixed_id() prefixed hex generation."""

    def test_format(self):
        result = new_prefixed_id("ast")
        assert result.startswith("ast_")
        assert len(result) == 4 + 16  # prefix + underscore + 16 hex chars

    def test_hex_suffix(self):
        result = new_prefixed_id("col")
        suffix = result.split("_", 1)[1]
        assert all(c in "0123456789abcdef" for c in suffix)


class TestNewSortableId:
    """Test new_sortable_id() time-sortable ID generation."""

    def test_format(self):
        result = new_sortable_id()
        assert "_" in result
        ts_part, rand_part = result.split("_")
        assert len(ts_part) == 12
        assert len(rand_part) == 12

    def test_ordering(self):
        """IDs generated later should sort after earlier ones."""
        import time

        id1 = new_sortable_id()
        time.sleep(0.002)
        id2 = new_sortable_id()
        assert id2 > id1


class TestValidateUuid:
    """Test validate_uuid() parsing and error handling."""

    def test_valid_uuid(self):
        uid = str(uuid.uuid4())
        result = validate_uuid(uid)
        assert str(result) == uid

    def test_invalid_uuid_raises(self):
        with pytest.raises(BadRequestError, match="Invalid id format"):
            validate_uuid("not-a-uuid")

    def test_custom_field_name(self):
        with pytest.raises(BadRequestError, match="Invalid asset_id format"):
            validate_uuid("bad", field_name="asset_id")

    def test_empty_string_raises(self):
        with pytest.raises(BadRequestError):
            validate_uuid("")


class TestIsValidUuid:
    """Test is_valid_uuid() boolean check."""

    def test_valid(self):
        assert is_valid_uuid(str(uuid.uuid4())) is True

    def test_invalid(self):
        assert is_valid_uuid("not-uuid") is False

    def test_empty(self):
        assert is_valid_uuid("") is False


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


class TestIdProperties:
    """Property-based tests for ID generation."""

    @settings(max_examples=200)
    @given(st.just(None))
    def test_new_id_always_valid_uuid4(self, _):
        """Every new_id() is a valid UUID4."""
        result = new_id()
        parsed = uuid.UUID(result)
        assert parsed.version == 4

    @settings(max_examples=100)
    @given(prefix=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=5))
    def test_prefixed_id_starts_with_prefix(self, prefix: str):
        """Prefixed IDs always start with the given prefix."""
        result = new_prefixed_id(prefix)
        assert result.startswith(f"{prefix}_")

    @settings(max_examples=100)
    @given(length=st.integers(min_value=1, max_value=32))
    def test_short_id_has_correct_length(self, length: int):
        """Short IDs always have the requested length."""
        result = new_short_id(length=length)
        assert len(result) == length

    @settings(max_examples=100)
    @given(uid=st.uuids())
    def test_validate_uuid_accepts_all_valid_uuids(self, uid: uuid.UUID):
        """validate_uuid accepts any valid UUID string."""
        result = validate_uuid(str(uid))
        assert result == uid

    @settings(max_examples=100)
    @given(
        s=st.text(min_size=1, max_size=50).filter(
            lambda x: (
                not re.match(
                    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                    x,
                    re.IGNORECASE,
                )
            )
        )
    )
    def test_is_valid_uuid_rejects_non_uuids(self, s: str):
        """is_valid_uuid returns False for non-UUID strings."""
        assert is_valid_uuid(s) is False
