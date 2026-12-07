"""Unit and property tests for BaseResponse extra=ignore behaviour.

Validates that BaseResponse silently drops unexpected fields (defense-in-depth
Layer 3) and serializes to camelCase.
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS
from shared_utilities.models import BaseResponse


# A concrete subclass for testing
class SampleResponse(BaseResponse):
    """Minimal BaseResponse subclass for testing."""

    item_id: str
    display_name: str
    is_active: bool = True


# ---------------------------------------------------------------------------
# Unit Tests
# ---------------------------------------------------------------------------


class TestBaseResponseExtraIgnore:
    """Unit tests for BaseResponse extra=ignore."""

    def test_ignores_pk_sk(self):
        """PK and SK are silently dropped during construction."""
        resp = SampleResponse(
            item_id="i1",
            display_name="Test",
            PK="TENANT#t1",
            SK="INDEX#i1",
        )
        dumped = resp.model_dump()
        assert "PK" not in dumped
        assert "SK" not in dumped
        assert dumped["item_id"] == "i1"

    def test_ignores_gsi_keys(self):
        """All GSI keys are silently dropped."""
        extra = {f"GSI{i}{suffix}": f"val" for i in range(1, 6) for suffix in ("PK", "SK")}
        resp = SampleResponse(item_id="i1", display_name="Test", **extra)
        dumped = resp.model_dump()
        for key in extra:
            assert key not in dumped

    def test_ignores_entity_type(self):
        """entityType is silently dropped."""
        resp = SampleResponse(
            item_id="i1",
            display_name="Test",
            entityType="SEARCH_INDEX",
        )
        dumped = resp.model_dump()
        assert "entityType" not in dumped

    def test_camel_case_serialization(self):
        """model_dump(by_alias=True) produces camelCase keys."""
        resp = SampleResponse(item_id="i1", display_name="Test", is_active=False)
        dumped = resp.model_dump(mode="json", by_alias=True)
        assert "itemId" in dumped
        assert "displayName" in dumped
        assert "isActive" in dumped
        assert dumped["itemId"] == "i1"
        assert dumped["displayName"] == "Test"
        assert dumped["isActive"] is False

    def test_declared_fields_preserved(self):
        """Declared fields are present in the output."""
        resp = SampleResponse(item_id="i1", display_name="Hello")
        dumped = resp.model_dump()
        assert dumped["item_id"] == "i1"
        assert dumped["display_name"] == "Hello"
        assert dumped["is_active"] is True


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------

_internal_key_st = st.sampled_from(sorted(_DYNAMO_INTERNAL_KEYS))
_value_st = st.one_of(st.text(max_size=30), st.integers(), st.booleans())

# Strategy for snake_case field names (valid Python identifiers, not internal keys)
_snake_field_st = st.from_regex(r"[a-z][a-z0-9]*(_[a-z0-9]+)*", fullmatch=True).filter(
    lambda k: (
        len(k) <= 30
        and k not in _DYNAMO_INTERNAL_KEYS
        and k not in {"item_id", "display_name", "is_active"}
    )
)


class TestBaseResponseProperties:
    """Property-based tests for BaseResponse."""

    @settings(max_examples=100)
    @given(
        extra_internal=st.dictionaries(_internal_key_st, _value_st, min_size=1, max_size=13),
    )
    def test_property_5_drops_unexpected_fields(self, extra_internal):
        """BaseResponse drops unexpected fields."""
        resp = SampleResponse(
            item_id="i1",
            display_name="Test",
            **extra_internal,
        )
        dumped = resp.model_dump()
        for key in extra_internal:
            assert key not in dumped

    @settings(max_examples=100)
    @given(
        item_id=st.text(min_size=1, max_size=20),
        display_name=st.text(min_size=1, max_size=50),
        is_active=st.booleans(),
    )
    def test_property_6_serializes_to_camel_case(self, item_id, display_name, is_active):
        """BaseResponse serializes to camelCase."""
        resp = SampleResponse(
            item_id=item_id,
            display_name=display_name,
            is_active=is_active,
        )
        dumped = resp.model_dump(mode="json", by_alias=True)
        # All keys must be camelCase equivalents of declared fields
        assert set(dumped.keys()) == {"itemId", "displayName", "isActive"}
        assert dumped["itemId"] == item_id
        assert dumped["displayName"] == display_name
        assert dumped["isActive"] == is_active
