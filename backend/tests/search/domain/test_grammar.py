"""Keyword grammar tests — precedence as a RULE, and fail-closed options.

The precedence invariant (plan A.5 #2) is the one users feel:

    comma binds LOOSEST · whitespace next · quotes tightest
"""

from __future__ import annotations

import pytest
from domain.grammar import TermKind, parse


class TestPrecedence:
    def test_comma_binds_loosest(self):
        """`woman singing, "live concert"` → (woman AND singing) OR "live concert"."""
        q = parse('woman singing, "live concert"', implicit_operator="and")
        assert len(q.groups) == 2
        assert [t.text for t in q.groups[0].terms] == ["woman", "singing"]
        assert q.groups[1].terms[0].kind is TermKind.PHRASE
        assert q.display == '(woman AND singing) OR ("live concert")'

    def test_single_group_needs_no_parens_in_display(self):
        assert parse("woman singing").display == "woman AND singing"

    def test_implicit_operator_is_profile_driven(self):
        assert parse("a b", implicit_operator="or").display == "a OR b"

    def test_quotes_bind_tightest_and_protect_commas(self):
        """A comma inside a phrase is content, not an alternative."""
        q = parse('"Boston, MA" jazz')
        assert len(q.groups) == 1
        assert q.groups[0].terms[0].text == "Boston, MA"

    def test_empty_and_whitespace_only_are_empty(self):
        assert parse("").is_empty
        assert parse("   ").is_empty
        assert parse(",,,").is_empty


class TestFailClosedOptions:
    def test_negation_off_by_default_keeps_the_word_literal(self):
        q = parse("-cat dog")
        assert q.groups[0].terms[0].negated is False
        assert q.groups[0].terms[0].text == "cat"

    def test_negation_on_when_permitted(self):
        q = parse("-cat dog", allow_negation=True)
        assert q.groups[0].terms[0].negated is True
        assert q.display == "NOT cat AND dog"

    def test_not_keyword_applies_to_the_following_term(self):
        q = parse("NOT cat", allow_negation=True)
        assert q.groups[0].terms[0].negated is True
        assert q.groups[0].terms[0].text == "cat"

    def test_quotes_off_treats_quote_as_a_character(self):
        q = parse('"live concert"', allow_quoted_phrases=False)
        assert all(t.kind is TermKind.WORD for t in q.groups[0].terms)

    def test_disallowed_explicit_operator_is_reported(self):
        q = parse("a AND b", allow_explicit_operators=False)
        assert "and" in q.rejected_operators

    def test_permitted_or_switches_the_group_operator(self):
        q = parse("a OR b", allowed_explicit_operators=("and", "or"))
        assert q.groups[0].operator == "or"

    def test_operator_word_is_not_searchable_content(self):
        q = parse("cat AND dog")
        assert [t.text for t in q.groups[0].terms] == ["cat", "dog"]


class TestTruncationEnumerates:
    """name what was dropped, never a bare boolean."""

    def test_dropped_terms_are_listed(self):
        q = parse("a b c d e", max_terms=2)
        assert q.truncated
        assert q.dropped_terms == ("c", "d", "e")

    def test_dropped_or_groups_are_listed(self):
        q = parse("a, b, c, d", max_or_groups=2)
        assert q.dropped_groups == ("c", "d")
        assert len(q.groups) == 2

    def test_untruncated_query_reports_nothing(self):
        assert parse("a b").truncated is False


class TestRobustness:
    """User input must never raise — a stray quote is not a 400."""

    def test_unbalanced_quote_is_recorded_not_raised(self):
        q = parse('unbalanced "quote here')
        assert q.unbalanced_quote is True
        assert not q.is_empty

    @pytest.mark.parametrize(
        "text",
        ['"', '""', "a,,b", "   ,   ", '"" ""', "-", "!", "NOT", "AND OR", 'a "b c'],
    )
    def test_pathological_input_never_raises(self, text):
        parse(text, allow_negation=True)

    def test_original_text_is_always_preserved(self):
        assert parse("  Alice  ").original_text == "  Alice  "

    def test_no_raw_operators_leak_into_term_text(self):
        """Nothing in the AST may carry query_string syntax."""
        q = parse("a* OR b~2 AND (c)", allow_negation=True)
        for group in q.groups:
            for term in group.terms:
                assert "(" not in term.text or term.kind is TermKind.PHRASE


class TestSerialization:
    def test_as_dict_carries_the_full_account(self):
        q = parse("a b, c", max_terms=2)
        payload = q.as_dict()
        assert payload["display"]
        assert payload["droppedTerms"] == ["c"]
        assert "groups" in payload
