"""Search-capability model tests.

The central invariant: Schema declares the CEILING, a profile narrows it, and
nothing here grants a query clause — only an activated projection binding does
(plan F.0). These tests pin that the capability vocabulary the capabilities
document derives can never contradict the searchable/filterable spine, because a
contradiction is how Bug 1 became invisible in the first place.

The V1 ``FieldDefinition`` validator and the resolver were the other two sites that
derived the same tuple; both were deleted with the legacy schema model (spec), so the document's derivation is the only one left.
"""

from __future__ import annotations

import pytest
from domain.capabilities import CapabilityField, _search_capability_entry
from domain.capability import (
    ALLOWED_KEYWORD_ELIGIBLE,
    ALLOWED_OPERATORS,
    ALLOWED_RESULT_RETURN_ELIGIBLE,
    default_keyword_eligible_for_type,
    default_operators_for_type,
)


def _entry(field_type: str = "string", *, searchable: bool = True, filterable: bool = False):
    return _search_capability_entry(
        CapabilityField(
            name="x", field_type=field_type, searchable=searchable, filterable=filterable
        )
    )


class TestSpineWins:
    def test_a_non_searchable_field_is_never_a_keyword_target(self):
        assert _entry(searchable=False)["keywordEligible"] == "none"

    def test_a_searchable_string_defaults_to_full_text(self):
        assert _entry("string")["keywordEligible"] == "fullText"

    @pytest.mark.parametrize("ftype", ["enum", "reference", "boolean"])
    def test_enum_like_fields_default_to_exact_only(self, ftype):
        """Analyzing an enum or a reference id produces nonsense matches."""
        assert _entry(ftype)["keywordEligible"] == "exactOnly"

    @pytest.mark.parametrize("ftype", ["number", "date", "datetime", "timecode"])
    def test_numeric_and_date_fields_are_not_keyword_targets(self, ftype):
        assert _entry(ftype)["keywordEligible"] == "none"

    @pytest.mark.parametrize("filterable", [True, False])
    def test_facet_and_inline_filter_track_filterable(self, filterable):
        entry = _entry(filterable=filterable)
        assert entry["facetEligible"] is filterable
        assert entry["inlineFilterEligible"] is filterable


class TestOperatorDefaults:
    def test_defaults_are_type_aware(self):
        assert "containsAny" in _entry("string")["allowedOperators"]
        assert "between" in _entry("date")["allowedOperators"]
        assert "containsAll" in _entry("array")["allowedOperators"]

    def test_every_default_is_in_the_allowed_vocabulary(self):
        for ftype in ("string", "enum", "array", "reference", "number", "date", "boolean"):
            for op in default_operators_for_type(ftype):
                assert op in ALLOWED_OPERATORS, (ftype, op)


class TestVocabularies:
    def test_vocabularies_are_closed(self):
        assert {"none", "exactOnly", "fullText"} == ALLOWED_KEYWORD_ELIGIBLE
        assert {"always", "authorizedOnly", "never"} == ALLOWED_RESULT_RETURN_ELIGIBLE

    def test_result_return_defaults_to_always_and_is_declared_not_enforced(self):
        """Field-level return authz is not yet enforced; the capability is declared."""
        assert _entry()["resultReturnEligible"] == "always"

    def test_every_derived_keyword_value_is_in_the_vocabulary(self):
        for ftype in ("string", "enum", "number", "date", "array", "reference", "boolean"):
            for searchable in (True, False):
                value = default_keyword_eligible_for_type(ftype, searchable=searchable)
                assert value in ALLOWED_KEYWORD_ELIGIBLE


class TestDeferredCapabilities:
    """Deferred capabilities must NOT be declared yet — declaring a capability the
    query path cannot serve is how the original silent-failure class started."""

    @pytest.mark.parametrize("deferred", ["semanticEligible", "cardEligible"])
    def test_phase_two_capability_is_absent(self, deferred):
        assert deferred not in _entry()
