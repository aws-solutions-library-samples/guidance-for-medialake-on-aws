"""Unit and property tests for strip_dynamo_keys.

Tests the shared utility function that removes DynamoDB internal keys
from raw item dicts (defense-in-depth Layer 1).
"""

import copy

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS, strip_dynamo_keys

# ---------------------------------------------------------------------------
# Unit Tests (sub-task 1.4)
# ---------------------------------------------------------------------------


class TestStripDynamoKeysUnit:
    """Unit tests for strip_dynamo_keys."""

    def test_strips_pk_and_sk(self):
        """PK and SK are removed from the result."""
        item = {"PK": "TENANT#t1", "SK": "INDEX#i1", "id": "i1", "name": "My Index"}
        result = strip_dynamo_keys(item)
        assert "PK" not in result
        assert "SK" not in result
        assert result == {"id": "i1", "name": "My Index"}

    def test_strips_all_gsi_keys(self):
        """All 10 GSI key fields (GSI1PK–GSI5SK) are removed."""
        item = {
            "GSI1PK": "g1pk",
            "GSI1SK": "g1sk",
            "GSI2PK": "g2pk",
            "GSI2SK": "g2sk",
            "GSI3PK": "g3pk",
            "GSI3SK": "g3sk",
            "GSI4PK": "g4pk",
            "GSI4SK": "g4sk",
            "GSI5PK": "g5pk",
            "GSI5SK": "g5sk",
            "name": "kept",
        }
        result = strip_dynamo_keys(item)
        for i in range(1, 6):
            assert f"GSI{i}PK" not in result
            assert f"GSI{i}SK" not in result
        assert result == {"name": "kept"}

    def test_strips_entity_type(self):
        """entityType is removed."""
        item = {"entityType": "SEARCH_INDEX", "id": "i1"}
        result = strip_dynamo_keys(item)
        assert "entityType" not in result
        assert result == {"id": "i1"}

    def test_preserves_business_fields(self):
        """Business fields like name, status, id are preserved."""
        item = {
            "PK": "pk",
            "SK": "sk",
            "entityType": "X",
            "id": "i1",
            "name": "Test",
            "status": "active",
            "description": "A description",
            "version": 3,
        }
        result = strip_dynamo_keys(item)
        assert result == {
            "id": "i1",
            "name": "Test",
            "status": "active",
            "description": "A description",
            "version": 3,
        }

    def test_does_not_mutate_original(self):
        """Original dict is not modified."""
        item = {"PK": "pk", "SK": "sk", "id": "i1"}
        original = copy.deepcopy(item)
        strip_dynamo_keys(item)
        assert item == original

    def test_extra_keys_strips_additional_keys(self):
        """extra_keys parameter removes custom keys like tenantId and ttl."""
        item = {"PK": "pk", "tenantId": "t1", "ttl": 9999, "id": "i1"}
        result = strip_dynamo_keys(item, extra_keys=frozenset({"tenantId", "ttl"}))
        assert result == {"id": "i1"}

    def test_empty_item_returns_empty_dict(self):
        """Empty input returns empty dict."""
        assert strip_dynamo_keys({}) == {}

    def test_item_with_no_internal_keys(self):
        """Item with only business fields returns same content."""
        item = {"id": "i1", "name": "Test", "status": "active"}
        result = strip_dynamo_keys(item)
        assert result == item
        assert result is not item  # new dict


# ---------------------------------------------------------------------------
# Property Tests (sub-task 1.5)
# ---------------------------------------------------------------------------

# Strategy: dict keys that are valid Python identifiers (business-like keys)
_business_key_st = st.text(
    min_size=1,
    max_size=30,
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="_"),
).filter(lambda k: k not in _DYNAMO_INTERNAL_KEYS and k[0].isalpha())

# Strategy: arbitrary JSON-safe values
_value_st = st.one_of(st.text(max_size=50), st.integers(), st.booleans(), st.none())

# Strategy: a dict mixing internal keys and business keys
_internal_key_st = st.sampled_from(sorted(_DYNAMO_INTERNAL_KEYS))

_extra_key_st = st.text(
    min_size=1,
    max_size=20,
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="_"),
).filter(lambda k: k not in _DYNAMO_INTERNAL_KEYS and k[0].isalpha())


class TestStripDynamoKeysProperties:
    """Property-based tests for strip_dynamo_keys."""

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=0, max_size=13),
        business_entries=st.dictionaries(_business_key_st, _value_st, min_size=0, max_size=10),
        extra_keys=st.frozensets(_extra_key_st, min_size=0, max_size=5),
    )
    def test_property_1_no_excluded_key_survives(
        self,
        internal_entries,
        business_entries,
        extra_keys,
    ):
        """No excluded key survives stripping."""
        # Build extra entries from the extra_keys set
        extra_entries = {k: "extra_val" for k in extra_keys}
        item = {**internal_entries, **business_entries, **extra_entries}
        result = strip_dynamo_keys(item, extra_keys=extra_keys if extra_keys else None)
        exclude = _DYNAMO_INTERNAL_KEYS | extra_keys
        for key in result:
            assert key not in exclude

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=0, max_size=13),
        business_entries=st.dictionaries(_business_key_st, _value_st, min_size=0, max_size=10),
    )
    def test_property_2_non_excluded_keys_preserved(
        self,
        internal_entries,
        business_entries,
    ):
        """All non-excluded keys are preserved with original values."""
        item = {**internal_entries, **business_entries}
        result = strip_dynamo_keys(item)
        for k, v in business_entries.items():
            assert k in result
            assert result[k] == v

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=0, max_size=5),
        business_entries=st.dictionaries(_business_key_st, _value_st, min_size=0, max_size=5),
    )
    def test_property_3_does_not_mutate_input(
        self,
        internal_entries,
        business_entries,
    ):
        """strip_dynamo_keys does not mutate the input."""
        item = {**internal_entries, **business_entries}
        snapshot = dict(item)
        strip_dynamo_keys(item)
        assert item == snapshot

    @settings(max_examples=100)
    @given(
        internal_entries=st.dictionaries(_internal_key_st, _value_st, min_size=0, max_size=5),
        business_entries=st.dictionaries(_business_key_st, _value_st, min_size=0, max_size=5),
    )
    def test_property_4_idempotent(
        self,
        internal_entries,
        business_entries,
    ):
        """strip_dynamo_keys is idempotent."""
        item = {**internal_entries, **business_entries}
        once = strip_dynamo_keys(item)
        twice = strip_dynamo_keys(once)
        assert once == twice
