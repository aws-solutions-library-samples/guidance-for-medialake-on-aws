"""Unit tests for the capability contract domain module.

Validates: matchStrategies / defaultKeyPolicy.

Covers ``validate_default_key_policy``, the declared match-strategy
vocabulary and its type-aware defaults. The ``FieldDefinition`` floors, the V1
presentation builder, the V1 compiler projection and the resolver floors were
deleted with the legacy schema model.
"""

from __future__ import annotations

import pytest

from schema.domain.capability import (
    ALLOWED_MATCH_STRATEGIES,
    default_match_strategies_for_type,
    validate_default_key_policy,
)
from schema.domain.errors import SchemaValidationError


class TestDeclaredMatchStrategies:
    def test_the_four_declared_strategies(self):
        assert frozenset({"exact", "prefix", "alias", "semantic"}) == ALLOWED_MATCH_STRATEGIES


class TestValidateDefaultKeyPolicy:
    def test_empty_list_passes(self):
        validate_default_key_policy([], set())

    def test_intrinsic_id_always_valid(self):
        validate_default_key_policy(["id"], set())

    def test_resolved_field_valid(self):
        validate_default_key_policy(["externalId"], {"externalId"})

    def test_ordered_multi_key_policy(self):
        validate_default_key_policy(["externalId", "slug", "id"], {"externalId", "slug"})

    def test_non_string_entry_rejected(self):
        with pytest.raises(SchemaValidationError):
            validate_default_key_policy([1], {"externalId"})  # type: ignore[list-item]

    def test_empty_string_entry_rejected(self):
        with pytest.raises(SchemaValidationError):
            validate_default_key_policy([""], {"externalId"})

    def test_unknown_key_rejected(self):
        with pytest.raises(SchemaValidationError):
            validate_default_key_policy(["ghost"], {"externalId"})


class TestDefaultMatchStrategiesHelper:
    def test_string_defaults(self):
        assert default_match_strategies_for_type("string", "title") == ["exact", "prefix"]

    def test_string_id_like_defaults(self):
        assert default_match_strategies_for_type("string", "personId") == ["exact"]
        assert default_match_strategies_for_type("string", "id") == ["exact"]

    def test_enum_defaults(self):
        assert default_match_strategies_for_type("enum", "status") == ["exact"]

    def test_reference_defaults(self):
        assert default_match_strategies_for_type("reference", "ref") == ["exact"]

    def test_number_has_no_default(self):
        assert default_match_strategies_for_type("number", "count") == []

    def test_boolean_has_no_default(self):
        assert default_match_strategies_for_type("boolean", "active") == []
