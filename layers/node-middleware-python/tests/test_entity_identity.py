"""Tests for entity identity: normalisation, identity keys, fuzzy scores, decisions.
"""

from __future__ import annotations

import pytest
from medialake_node_core.entity_identity import (
    DEFAULT_LINK_THRESHOLD,
    MAX_KEY_LENGTH,
    MatchScore,
    choose_identity,
    comparable,
    decide,
    default_policy,
    identity_key,
    is_resolved,
    name_similarity,
    normalise_name,
    score_candidate,
)


class TestNormalise:
    def test_case_whitespace_and_edges(self):
        assert normalise_name("  Jerold   POWERS. ") == "jerold powers"

    def test_nfkc_folds_compatibility_forms(self):
        assert normalise_name(
            "\uff2a\uff45\uff52\uff4f\uff4d\uff45"
        )  # fullwidth "Jerold" == "jerome"

    def test_keeps_accents_and_inner_punctuation_for_keys(self):
        assert normalise_name("Müller") != normalise_name("Muller")
        assert normalise_name("AT&T") == "at&t"

    def test_titles_and_suffixes_only_when_asked(self):
        assert normalise_name("Sen. Ty Sutton") == "sen. ty sutton"
        assert normalise_name("Sen. Ty Sutton", strip_titles=True) == "ty sutton"
        assert normalise_name("Acme Holdings, Inc.", strip_legal_suffixes=True) == "acme holdings"

    def test_a_title_alone_is_kept(self):
        assert normalise_name("President", strip_titles=True) == "president"

    def test_none_and_blank(self):
        assert normalise_name(None) == ""
        assert normalise_name("  ") == ""

    def test_comparable_drops_accents_titles_and_punctuation(self):
        assert comparable("Dr. José  Müller-Smith") == "jose muller smith"


class TestIdentityKey:
    def test_external_id(self):
        key = identity_key("person", external_id=("wikidata", "Q123"))
        assert key == "identity:v1:person:ext:wikidata:Q123"

    def test_name(self):
        assert identity_key("topic", name=" Politics ") == "identity:v1:topic:name:politics"

    def test_name_with_corroboration(self):
        key = identity_key(
            "person", name="Jerold Powers", corroboration=("affiliation", "Federal Reserve")
        )
        assert key == "identity:v1:person:name+affiliation:jerold powers|federal reserve"

    def test_reserved_characters_cannot_forge_another_key(self):
        # "a|b" as a name must not produce the same key as name "a" corroborated by "b".
        forged = identity_key("person", name="a|b", corroboration=("f", "c"))
        honest = identity_key("person", name="a", corroboration=("f", "b|c"))
        assert forged != honest
        assert "%7C" in forged

    def test_same_identity_same_key_regardless_of_spelling_noise(self):
        assert identity_key("org", name="ACME  Corp") == identity_key("org", name="acme corp.")

    def test_long_keys_are_bounded_and_stable(self):
        a = identity_key("topic", name="x" * 2000)
        b = identity_key("topic", name="x" * 2000)
        c = identity_key("topic", name="x" * 1999)
        assert len(a) <= MAX_KEY_LENGTH
        assert a == b and a != c

    @pytest.mark.parametrize(
        "kwargs",
        [
            {},
            {"name": "  "},
            {"external_id": ("k", "")},
            {"external_id": ("k", "v"), "name": "x"},
            {"name": "x", "corroboration": ("affiliation", " ")},
        ],
    )
    def test_invalid_calls_raise(self, kwargs):
        with pytest.raises(ValueError):
            identity_key("person", **kwargs)

    def test_type_is_required(self):
        with pytest.raises(ValueError):
            identity_key(" ", name="x")


class TestChooseIdentity:
    def test_people_default_to_corroborate_others_to_resolve(self):
        assert default_policy("person") == "corroborate"
        assert default_policy("Person") == "corroborate"
        assert default_policy("organization") == "resolve"

    def test_external_id_wins_over_everything(self):
        choice = choose_identity(
            "person",
            "Jerold Powers",
            external_ids={"wikidata": "Q1", "imdb": "nm2"},
            external_id_key="imdb",
        )
        assert choice.key == "identity:v1:person:ext:imdb:nm2"
        assert choice.basis == "external_id"

    def test_same_name_people_with_different_affiliations_get_different_keys(self):
        """two people with one name stay two entities."""
        a = choose_identity(
            "person",
            "John Smith",
            corroborate_with=["affiliation"],
            fields={"affiliation": "Acme"},
        )
        b = choose_identity(
            "person",
            "John Smith",
            corroborate_with=["affiliation"],
            fields={"affiliation": "Globex"},
        )
        same = choose_identity(
            "person",
            "john  smith",
            corroborate_with=["affiliation"],
            fields={"affiliation": "ACME"},
        )
        assert a.key != b.key
        assert a.key == same.key
        assert a.basis == "name+affiliation"

    def test_a_scope_keys_an_uncorroborated_person_to_its_context(self):
        choice = choose_identity("person", "Nina Hadley", scope=("asset", "asset-1"))
        assert choice.key == "identity:v1:person:name+asset:nina hadley|asset-1"
        assert choice.basis == "name+asset" and choice.uncorroborated is True
        other = choose_identity("person", "Nina Hadley", scope=("asset", "asset-2"))
        assert other.key != choice.key

    def test_a_corroborating_value_still_wins_over_the_scope(self):
        choice = choose_identity(
            "person",
            "Nina Hadley",
            corroborate_with=["affiliation"],
            fields={"affiliation": "Northwind"},
            scope=("asset", "asset-1"),
        )
        assert choice.basis == "name+affiliation" and choice.uncorroborated is False

    @pytest.mark.parametrize("scope", [("asset", ""), ("", "asset-1"), ("asset", None)])
    def test_an_empty_scope_is_no_scope(self, scope):
        choice = choose_identity("person", "Nina Hadley", scope=scope)
        assert choice.key is None and choice.uncorroborated is True

    def test_a_scope_does_not_touch_resolve_types(self):
        choice = choose_identity("organization", "Northwind", scope=("asset", "asset-1"))
        assert choice.key == "identity:v1:organization:name:northwind"

    def test_uncorroborated_person_is_unkeyed_and_flagged(self):
        choice = choose_identity("person", "John Smith", corroborate_with=["affiliation"])
        assert choice.key is None
        assert choice.uncorroborated is True

    def test_first_corroborating_field_with_a_value_wins(self):
        choice = choose_identity(
            "person",
            "John Smith",
            corroborate_with=["faceId", "affiliation"],
            fields={"faceId": "", "affiliation": "Acme"},
        )
        assert choice.basis == "name+affiliation"

    def test_resolve_keys_on_name(self):
        assert choose_identity("topic", "Politics").key == "identity:v1:topic:name:politics"

    def test_create_policy_is_always_unkeyed(self):
        choice = choose_identity("topic", "Politics", policy="create", external_ids={"k": "v"})
        assert choice.key is None and not choice.uncorroborated

    def test_no_name_no_id_is_unkeyed(self):
        assert choose_identity("topic", "  ").key is None

    def test_unknown_policy_raises(self):
        with pytest.raises(ValueError):
            choose_identity("topic", "x", policy="merge")


class TestNameSimilarity:
    def test_exact_after_comparable_form(self):
        assert name_similarity("Sen. Ty Sutton", "ty sutton") == (1.0, "name_exact")

    def test_subset_does_not_score_as_equal(self):
        """'Northwind' must not resolve to 'Northwind Economics'."""
        score, _ = name_similarity("Northwind", "Northwind Economics")
        assert score < 0.75

    def test_initial_matches_given_name_for_people(self):
        score, method = name_similarity("J. Powers", "Jerold Powers", person=True)
        assert method == "person_name" and 0.75 <= score < DEFAULT_LINK_THRESHOLD

    def test_middle_initial_is_compatible(self):
        score, _ = name_similarity("Jerold H. Powers", "Jerold Powers", person=True)
        assert score >= 0.85

    def test_surname_alone_is_not_evidence(self):
        score, _ = name_similarity("Powers", "Jerold Powers", person=True)
        assert score < 0.75

    def test_conflicting_given_names_score_low(self):
        score, _ = name_similarity("Colin Powers", "Jerold Powers", person=True)
        assert score < 0.75

    def test_typo_scores_high_on_characters(self):
        score, method = name_similarity("Haylee Ryons", "Hayleigh Ryons")
        assert method == "fuzzy_chars" and score >= 0.8

    def test_accents_compare_equal(self):
        assert name_similarity("José Müller", "Jose Muller")[0] == 1.0


class TestScoreCandidate:
    def _candidate(self, **kw):
        base = {"entityId": "e-1", "entityTypeId": "person", "name": "Jerold Powers"}
        base.update(kw)
        return base

    def test_external_id_is_decisive(self):
        s = score_candidate(
            {"name": "J Powers", "externalIds": {"wikidata": "Q1"}},
            self._candidate(externalIds={"wikidata": "Q1"}),
            entity_type_id="person",
        )
        assert s.score == 1.0 and s.method == "external_id" and s.corroborated

    def test_other_type_scores_zero(self):
        s = score_candidate(
            {"name": "Jerold Powers"},
            self._candidate(entityTypeId="organization"),
            entity_type_id="person",
        )
        assert s.score == 0.0

    def test_exact_person_name_alone_is_capped_below_link(self):
        """for people, name evidence alone reaches review, never a link."""
        s = score_candidate({"name": "Jerold Powers"}, self._candidate(), entity_type_id="person")
        assert s.capped and s.score < DEFAULT_LINK_THRESHOLD
        assert decide([s]).action == "review"

    def test_corroborated_person_links(self):
        s = score_candidate(
            {"name": "Jerold Powers", "affiliation": "Federal Reserve"},
            self._candidate(metadata={"profile": {"affiliation": "federal reserve"}}),
            entity_type_id="person",
            corroborate_with=["affiliation"],
        )
        assert s.corroborated and not s.capped
        assert decide([s]).action == "link"

    def test_conflicting_corroboration_does_not_link(self):
        s = score_candidate(
            {"name": "John Smith", "affiliation": "Acme"},
            self._candidate(name="John Smith", affiliation="Globex"),
            entity_type_id="person",
            corroborate_with=["affiliation"],
        )
        assert "conflicts:affiliation" in s.reasons
        assert decide([s]).action != "link"

    def test_alias_match_is_reported_as_alias(self):
        s = score_candidate(
            {"name": "Fed"},
            {
                "entityId": "e-2",
                "entityTypeId": "organization",
                "name": "Federal Reserve",
                "aliases": ["Fed"],
            },
            entity_type_id="organization",
        )
        assert s.score == 1.0 and s.method == "alias_exact"
        assert decide([s]).action == "link"

    def test_person_initials_apply_under_resolve_too(self):
        s = score_candidate(
            {"name": "J. Powers"},
            self._candidate(),
            entity_type_id="person",
            policy="resolve",
        )
        assert s.method == "person_name" and not s.capped

    def test_organisation_name_links_without_corroboration(self):
        s = score_candidate(
            {"name": "Acme Inc."},
            {"entityId": "e-3", "entityTypeId": "organization", "name": "ACME"},
            entity_type_id="organization",
        )
        assert decide([s]).action == "link"


class TestDecide:
    def test_bands(self):
        def at(score):
            return MatchScore("e", score, "m")

        assert decide([at(0.95)]).action == "link"
        assert decide([at(0.80)]).action == "review"
        assert decide([at(0.50)]).action == "create"
        assert decide([]).action == "create"

    def test_best_candidate_is_chosen(self):
        d = decide([MatchScore("a", 0.5, "m"), MatchScore("b", 0.93, "m")])
        assert d.action == "link" and d.best.entity_id == "b"

    def test_thresholds_are_validated(self):
        with pytest.raises(ValueError):
            decide([], link_threshold=0.5, review_threshold=0.8)


class TestOutcomes:
    def test_resolved_flags(self):
        assert is_resolved("matched_fuzzy") and is_resolved("merged_redirect")
        assert not is_resolved("created") and not is_resolved("review")

    def test_unknown_outcome_raises(self):
        with pytest.raises(ValueError):
            is_resolved("maybe")
