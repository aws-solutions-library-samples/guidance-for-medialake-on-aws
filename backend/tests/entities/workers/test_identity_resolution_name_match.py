"""Unit tests for the name-similarity signal used by identity resolution.

The measure exists to route *doubtful* pairs to human review — never to
auto-merge — so it is intentionally fuzzier than the exact/token-subset rule
``collect-entities`` uses on its auto-accept path. These tests pin the three
properties that matter:

- it catches abbreviations ("Calloway" ⊆ "Edmund Calloway") and spelling variants
  ("Anne-Katrine Pedersen" vs "Katrin Pedersen") that token containment misses;
- a single shared common first name is NOT enough on its own, so two different
  people who happen to share one do not get flagged;
- it works across surface forms (name vs alias), mirroring the exact-match
  symmetry the collector already applies.
"""

from __future__ import annotations

from workers.identity_resolution.name_match import (
    best_name_similarity,
    name_similarity,
)
from workers.identity_resolution.resolver import NAME_SIMILARITY_REVIEW_THRESHOLD


class TestNameSimilarityBounds:
    def test_identical_names_score_one(self):
        assert name_similarity("Marianne Delcour", "Marianne Delcour") == 1.0

    def test_empty_names_score_zero(self):
        assert name_similarity("", "Anything") == 0.0
        assert name_similarity("Anything", "") == 0.0
        assert name_similarity("", "") == 0.0

    def test_case_and_spacing_insensitive(self):
        assert name_similarity("anne -katrine", "Anne-Katrine") == 1.0


class TestFlagsDoubtfulPairs:
    """Pairs that MUST reach review (score at or above the name bar)."""

    def test_abbreviation_is_flagged(self):
        assert name_similarity("Calloway", "Edmund Calloway") >= NAME_SIMILARITY_REVIEW_THRESHOLD
        assert name_similarity("Ashby", "Warren Ashby") >= NAME_SIMILARITY_REVIEW_THRESHOLD

    def test_spelling_variant_is_flagged(self):
        # Token containment misses this ("katrin" != "katrine"); the fuzzy
        # measure does not, which is the whole point of scoring for review.
        assert (
            name_similarity("Anne-Katrine Pedersen", "Katrin Pedersen")
            >= NAME_SIMILARITY_REVIEW_THRESHOLD
        )

    def test_surname_plus_near_first_name_is_flagged(self):
        assert (
            name_similarity("Marianne Delcour", "Mariane Delacour")
            >= NAME_SIMILARITY_REVIEW_THRESHOLD
        )


class TestDoesNotFlagDistinctPeople:
    """Pairs that must NOT reach review."""

    def test_unrelated_names_score_low(self):
        assert name_similarity("Marco Pellegrin", "Legal Issues") < NAME_SIMILARITY_REVIEW_THRESHOLD

    def test_shared_common_first_name_alone_is_not_enough(self):
        # Same first name, clearly different surnames: two different people.
        assert name_similarity("Mario Rossi", "Mario Bianchi") < NAME_SIMILARITY_REVIEW_THRESHOLD


class TestBestNameSimilarityAcrossSurfaceForms:
    def test_matches_on_an_alias_not_only_the_name(self):
        # Asset 1 keeps the tidy name and the reading as an alias; asset 2
        # arrives with the reading as its name. Name-to-name would miss it.
        ours = ["Marianne Delcour", "Mariane Delacour"]
        theirs = ["Mariane Delacour"]
        assert best_name_similarity(ours, theirs) == 1.0

    def test_empty_surface_forms_are_skipped(self):
        assert best_name_similarity(["", "Edmund Calloway"], ["Calloway", ""]) >= (
            NAME_SIMILARITY_REVIEW_THRESHOLD
        )

    def test_no_overlap_scores_low(self):
        assert best_name_similarity(["Alice"], ["Bob"]) < NAME_SIMILARITY_REVIEW_THRESHOLD


def test_initials_with_and_without_periods_are_the_same_name():
    """`R.T. Kessler` and `RT Kessler` are one name, the rule search
    uses too — they were tokenised as `j d kessler` vs `rt kessler`."""
    from workers.identity_resolution.name_match import name_similarity

    assert name_similarity("R.T. Kessler", "RT Kessler") == 1.0
