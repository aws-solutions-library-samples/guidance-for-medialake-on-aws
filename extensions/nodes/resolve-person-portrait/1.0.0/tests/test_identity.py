"""Identity gate tests.

The cases that matter are the REFUSALS, because this node publishes a photograph of
a real person. Several are taken from live Wikidata responses observed while
building the node, and are noted as such.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from identity import (  # noqa: E402
    REASON_AMBIGUOUS,
    REASON_NAME_MISMATCH,
    REASON_NO_CANDIDATES,
    REASON_NO_QUERY,
    REASON_NOT_HUMAN,
    PersonCandidate,
    candidates_from_search,
    choose_person,
    name_accounted_for,
    name_sequence,
    wikidata_id_from_external_ids,
)

HUMAN = ("Q5",)


def person(qid, label, *, aliases=(), instance_of=HUMAN, image="Portrait.jpg", rank=0):
    return PersonCandidate(
        qid=qid,
        label=label,
        aliases=tuple(aliases),
        instance_of=tuple(instance_of),
        image_filename=image,
        rank=rank,
    )


class TestNameAccountedFor:
    """Every distinctive token of the NAME must appear in the label."""

    def test_exact_match(self):
        assert name_accounted_for("Grace Hopper", "Grace Hopper")

    def test_label_may_carry_more_words(self):
        # The real Wikidata label for Q11641 is the full form.
        assert name_accounted_for("Grace Hopper", "Grace Brewster Murray Hopper")

    def test_shared_first_name_alone_is_refused(self):
        # THE case that motivates this module differing from resolve-entity-location,
        # whose one-shared-word rule would accept this.
        assert not name_accounted_for("Grace Hopper", "Grace Kelly")

    def test_shared_surname_alone_is_refused(self):
        assert not name_accounted_for("Alan Turing", "Eva Turing")

    def test_initials_in_the_name_are_not_required(self):
        assert name_accounted_for("Grace M. Hopper", "Grace Hopper")

    def test_honorifics_are_ignored(self):
        assert name_accounted_for("Dr Grace Hopper", "Grace Hopper")
        assert name_accounted_for("Commodore Grace Hopper", "Grace Hopper")

    def test_nobiliary_particles_are_ignored(self):
        assert name_accounted_for("Ludwig van Beethoven", "Ludwig Beethoven")

    def test_diacritics_fold(self):
        assert name_accounted_for("Bjork Gudmundsdottir", "Björk Guðmundsdóttir")

    def test_letters_nfkd_cannot_decompose_still_fold(self):
        # ð, ø, ł, þ, æ are distinct letters, not base+mark, so NFKD alone leaves
        # them and the gate refuses Nordic and Polish names.
        assert name_accounted_for("Soren Kierkegaard", "Søren Kierkegaard")
        assert name_accounted_for("Lech Walesa", "Lech Wałęsa")
        assert name_accounted_for("Thorbjorn Jagland", "Þorbjørn Jagland")

    def test_apostrophes_do_not_break_a_name(self):
        assert name_accounted_for("O'Brien", "OBrien")
        assert name_accounted_for("Conor O'Brien", "Conor O’Brien")

    def test_hyphenated_name_matches_spaced_label(self):
        assert name_accounted_for("Jean-Luc Picard", "Jean Luc Picard")

    def test_an_alias_may_satisfy_it(self):
        assert name_accounted_for("Lady Zora", "Stella Garnier", "Lady Zora")

    def test_empty_name_is_refused_not_accepted(self):
        # Opposite of the location node on purpose: absent evidence must not read
        # as agreement when the output is a photograph of a person.
        assert not name_accounted_for("", "Grace Hopper")

    def test_name_of_only_particles_is_refused(self):
        assert not name_accounted_for("van de", "Grace Hopper")

    def test_case_insensitive(self):
        assert name_accounted_for("GRACE HOPPER", "grace hopper")


class TestChoosePerson:
    def test_single_human_with_image_resolves(self):
        decision = choose_person("Grace Hopper", [person("Q11641", "Grace Hopper")])
        assert decision.resolved
        assert decision.chosen.qid == "Q11641"

    def test_no_candidates(self):
        assert choose_person("Nobody At All", []).reason == REASON_NO_CANDIDATES

    def test_blank_name(self):
        assert choose_person("  ", [person("Q1", "X")]).reason == REASON_NO_QUERY

    def test_non_human_candidates_only(self):
        # Live: searching "Grace Hopper" returns the college (Q5019758) and a
        # transatlantic cable (Q104879901) alongside the person.
        college = person("Q5019758", "Grace Hopper College", instance_of=("Q1663017",))
        cable = person("Q104879901", "Grace Hopper", instance_of=("Q1211217",))
        assert choose_person("Grace Hopper", [college, cable]).reason == REASON_NOT_HUMAN

    def test_the_human_is_picked_out_of_a_mixed_result(self):
        college = person("Q5019758", "Grace Hopper College", instance_of=("Q1663017",))
        human = person("Q11641", "Grace Hopper")
        cable = person("Q104879901", "Grace Hopper", instance_of=("Q1211217",))
        decision = choose_person("Grace Hopper", [college, human, cable])
        assert decision.resolved and decision.chosen.qid == "Q11641"

    def test_name_mismatch_when_only_a_different_person_matches(self):
        decision = choose_person("Grace Hopper", [person("Q40167", "Grace Kelly")])
        assert decision.reason == REASON_NAME_MISMATCH

    def test_two_real_people_with_the_name_is_ambiguous(self):
        decision = choose_person(
            "John Smith",
            [person("Q1", "John Smith", rank=0), person("Q2", "John Smith", rank=1)],
        )
        assert decision.reason == REASON_AMBIGUOUS
        assert decision.chosen is None

    def test_ambiguity_is_not_resolved_by_search_rank(self):
        # Rank is popularity. Publishing the more famous namesake on someone
        # else's profile is the specific mistake this refuses to make.
        decision = choose_person(
            "John Smith",
            [person("Q_famous", "John Smith", rank=0), person("Q_other", "John Smith", rank=1)],
        )
        assert not decision.resolved

    def test_a_human_without_an_image_is_still_identified(self):
        # Deliberately changed. It used to be refused here as `no_image`, which
        # stopped the search at the first source — but a person Wikidata can
        # identify and has no curated portrait for is precisely who the fallback
        # providers exist to serve. "No image" is now the Commons provider's
        # verdict, not an identity failure.
        decision = choose_person("Fei-Fei Li", [person("Q112239642", "Fei-Fei Li", image=None)])
        assert decision.resolved
        assert decision.chosen.qid == "Q112239642"
        assert decision.chosen.image_filename is None

    def test_a_namesake_without_an_image_still_causes_ambiguity(self):
        # THE tempting wrong optimisation. Live Wikidata has four humans named
        # "Grace Kelly" and only two carry a P18; filtering to those WITH an image
        # before counting would leave one and "resolve" it. That publishes the
        # actress's face on the jazz musician's profile. A namesake with no portrait
        # is still evidence that the name does not identify one person.
        decision = choose_person(
            "Grace Kelly",
            [
                person("Q3925", "Grace Kelly", image="Kelly.jpg"),
                person("Q112088486", "Grace Kelly", image=None),
            ],
        )
        assert decision.reason == REASON_AMBIGUOUS
        assert decision.chosen is None

    def test_three_namesakes_with_no_images_still_refuse(self):
        decision = choose_person(
            "John Smith",
            [person(f"Q{i}", "John Smith", image=None) for i in range(1, 4)],
        )
        assert decision.reason == REASON_AMBIGUOUS

    def test_a_non_human_namesake_does_not_cause_ambiguity(self):
        # Live: "Ada Lovelace" returns the mathematician plus an Nvidia GPU
        # architecture, a podcast episode and an award. Only the human counts, which
        # is what keeps ordinary names working.
        decision = choose_person(
            "Ada Lovelace",
            [
                person("Q7259", "Ada Lovelace"),
                person("Q114068528", "Ada Lovelace", instance_of=("Q1004696",), image=None),
                person("Q87282992", "Ada Lovelace", instance_of=("Q1983062",), image=None),
            ],
        )
        assert decision.resolved and decision.chosen.qid == "Q7259"

    def test_considered_is_always_reported(self):
        candidates = [person("Q1", "Grace Kelly")]
        assert len(choose_person("Grace Hopper", candidates).considered) == 1

    def test_name_agreement_can_be_disabled(self):
        decision = choose_person(
            "Anything", [person("Q11641", "Grace Hopper")], require_name_agreement=False
        )
        assert decision.resolved

    def test_disabling_agreement_still_requires_a_human(self):
        decision = choose_person(
            "Anything",
            [person("Q1", "Some Building", instance_of=("Q41176",))],
            require_name_agreement=False,
        )
        assert decision.reason == REASON_NOT_HUMAN


class TestCandidatesFromSearch:
    def test_parses_a_live_shaped_response(self):
        hits = [{"id": "Q11641", "label": "Grace Hopper", "description": "computer scientist"}]
        claims = {
            "Q11641": {
                "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
                "P18": [{"mainsnak": {"datavalue": {"value": "Hopper.jpg"}}}],
            }
        }
        (candidate,) = candidates_from_search(hits, claims)
        assert candidate.qid == "Q11641"
        assert candidate.is_human
        assert candidate.image_filename == "Hopper.jpg"

    def test_a_snak_with_no_datavalue_is_not_an_error(self):
        # Wikidata's "no value"/"unknown value" is a real state.
        claims = {"Q1": {"P18": [{"mainsnak": {"snaktype": "novalue"}}]}}
        (candidate,) = candidates_from_search([{"id": "Q1", "label": "X"}], claims)
        assert candidate.image_filename is None

    def test_malformed_hits_are_skipped_not_raised_on(self):
        got = candidates_from_search(["nonsense", {"no_id": 1}, {"id": "Q1", "label": "X"}])
        assert [c.qid for c in got] == ["Q1"]

    def test_non_list_input(self):
        assert candidates_from_search(None) == []

    def test_matched_alias_is_captured(self):
        hits = [
            {
                "id": "Q1",
                "label": "Stella Garnier",
                "match": {"type": "alias", "text": "Lady Zora"},
            }
        ]
        (candidate,) = candidates_from_search(hits)
        assert "Lady Zora" in candidate.aliases

    def test_rank_follows_search_order(self):
        got = candidates_from_search([{"id": "Q1"}, {"id": "Q2"}])
        assert [c.rank for c in got] == [0, 1]


def _time_claim(time, rank="normal"):
    return {"rank": rank, "mainsnak": {"datavalue": {"value": {"time": time}}}}


class TestStatementRanks:
    """Wikidata statement ORDER means nothing; RANK does."""

    def test_a_preferred_birth_year_beats_an_earlier_normal_one(self):
        # Q215562 as served live: normal 1817, normal 1818, preferred 1818-02-14.
        claims = {
            "Q215562": {
                "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
                "P569": [
                    _time_claim("+1817-02-00T00:00:00Z"),
                    _time_claim("+1818-02-00T00:00:00Z"),
                    _time_claim("+1818-02-14T00:00:00Z", "preferred"),
                ],
                "P570": [
                    _time_claim("+1895-02-20T00:00:00Z", "preferred"),
                    _time_claim("+1895-00-00T00:00:00Z"),
                ],
            }
        }
        (c,) = candidates_from_search([{"id": "Q215562", "label": "Frederick Douglass"}], claims)
        assert (c.birth_year, c.death_year) == (1818, 1895)

    def test_a_deprecated_statement_is_never_used(self):
        claims = {
            "Q1": {
                "P569": [_time_claim("+1700-01-01T00:00:00Z", "deprecated")],
                "P18": [
                    {"rank": "deprecated", "mainsnak": {"datavalue": {"value": "Wrong.jpg"}}},
                    {"mainsnak": {"datavalue": {"value": "Right.jpg"}}},
                ],
                "P1157": [{"rank": "deprecated", "mainsnak": {"datavalue": {"value": "X000001"}}}],
            }
        }
        (c,) = candidates_from_search([{"id": "Q1", "label": "X"}], claims)
        assert c.birth_year is None
        assert c.image_filename == "Right.jpg"
        assert c.bioguide_id is None

    def test_a_preferred_image_is_the_representative_one(self):
        claims = {
            "Q1": {
                "P18": [
                    {"mainsnak": {"datavalue": {"value": "Older.jpg"}}},
                    {"rank": "preferred", "mainsnak": {"datavalue": {"value": "Chosen.jpg"}}},
                ]
            }
        }
        (c,) = candidates_from_search([{"id": "Q1", "label": "X"}], claims)
        assert c.image_filename == "Chosen.jpg"

    def test_a_deprecated_human_claim_does_not_make_a_person(self):
        claims = {
            "Q1": {
                "P31": [{"rank": "deprecated", "mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}]
            }
        }
        (c,) = candidates_from_search([{"id": "Q1", "label": "X"}], claims)
        assert not c.is_human

    def test_any_non_deprecated_human_claim_does(self):
        claims = {
            "Q1": {
                "P31": [
                    # "mononymous person" — a real second P31 on some human items.
                    {"rank": "preferred", "mainsnak": {"datavalue": {"value": {"id": "Q2985549"}}}},
                    {"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}},
                ]
            }
        }
        (c,) = candidates_from_search([{"id": "Q1", "label": "X"}], claims)
        assert c.is_human


class TestWikidataIdFromExternalIds:
    """Both shapes, because the platform uses both — see the function's docstring."""

    def test_reads_the_dict_shape_the_entity_api_returns(self):
        # GET /entities/{id} returns {"wikidata": "Q11641"}. VERIFIED live.
        assert wikidata_id_from_external_ids({"wikidata": "Q11641"}) == "Q11641"

    def test_reads_the_list_shape_entitycreated_carries(self):
        assert wikidata_id_from_external_ids(["wikidata:Q7259"]) == "Q7259"

    def test_source_spelling_is_tolerated_in_both_shapes(self):
        assert wikidata_id_from_external_ids({"Wikidata_QID": "q7259"}) == "Q7259"
        assert wikidata_id_from_external_ids(["Wikidata_QID:q7259"]) == "Q7259"

    def test_other_sources_are_ignored_in_both_shapes(self):
        assert wikidata_id_from_external_ids({"imdb": "nm0000001", "viaf": "12345"}) is None
        assert wikidata_id_from_external_ids(["imdb:nm0000001", "viaf:12345"]) is None

    def test_a_non_qid_value_is_refused_in_both_shapes(self):
        # Stops a mis-scoped id smuggling in a search term.
        for bad in ("Grace Hopper", "Q0", "P31", ""):
            assert wikidata_id_from_external_ids({"wikidata": bad}) is None, bad
            assert wikidata_id_from_external_ids([f"wikidata:{bad}"]) is None, bad

    def test_a_wikidata_key_among_others_is_found(self):
        assert (
            wikidata_id_from_external_ids({"imdb": "nm0000001", "wikidata": "Q11641", "viaf": "1"})
            == "Q11641"
        )

    def test_first_stated_id_wins_in_the_list_shape(self):
        assert wikidata_id_from_external_ids(["wikidata:Q1", "wikidata:Q2"]) == "Q1"

    def test_tolerates_junk(self):
        assert wikidata_id_from_external_ids(None) is None
        assert wikidata_id_from_external_ids({}) is None
        assert wikidata_id_from_external_ids([]) is None
        assert wikidata_id_from_external_ids(["no-colon", 42, None]) is None
        assert wikidata_id_from_external_ids({"wikidata": None}) is None
        assert wikidata_id_from_external_ids({None: "Q1"}) is None
        assert wikidata_id_from_external_ids("wikidata:Q1") is None


class TestClaimsTheFallbacksNeed:
    """Real claim shapes, from a live ``wbgetentities`` for Grace Hopper and Castellan."""

    HOPPER_CLAIMS = {
        "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
        "P569": [{"mainsnak": {"datavalue": {"value": {"time": "+1906-12-09T00:00:00Z"}}}}],
        "P570": [{"mainsnak": {"datavalue": {"value": {"time": "+1992-01-01T00:00:00Z"}}}}],
        "P244": [{"mainsnak": {"datavalue": {"value": "n83175996"}}}],
    }
    CASTELLAN_CLAIMS = {
        "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
        "P569": [{"mainsnak": {"datavalue": {"value": {"time": "+1940-03-26T00:00:00Z"}}}}],
        "P1157": [{"mainsnak": {"datavalue": {"value": "P000197"}}}],
    }

    def test_birth_and_death_years_are_read(self):
        (c,) = candidates_from_search(
            [{"id": "Q11641", "label": "Grace Hopper"}], {"Q11641": self.HOPPER_CLAIMS}
        )
        assert (c.birth_year, c.death_year) == (1906, 1992)

    def test_a_living_person_has_no_death_year(self):
        (c,) = candidates_from_search(
            [{"id": "Q170581", "label": "Nadine Castellan"}], {"Q170581": self.CASTELLAN_CLAIMS}
        )
        assert c.birth_year == 1940
        assert c.death_year is None

    def test_authority_identifiers_are_read(self):
        (h,) = candidates_from_search([{"id": "Q11641"}], {"Q11641": self.HOPPER_CLAIMS})
        (p,) = candidates_from_search([{"id": "Q170581"}], {"Q170581": self.CASTELLAN_CLAIMS})
        assert h.lcnaf_id == "n83175996"
        assert p.bioguide_id == "P000197"

    def test_a_bce_year_keeps_its_sign(self):
        claims = {
            "P569": [{"mainsnak": {"datavalue": {"value": {"time": "-0100-00-00T00:00:00Z"}}}}]
        }
        (c,) = candidates_from_search([{"id": "Q1"}], {"Q1": claims})
        assert c.birth_year == -100

    def test_year_precision_is_still_read(self):
        # Wikidata records a year-only date with zeroed month and day.
        claims = {
            "P570": [{"mainsnak": {"datavalue": {"value": {"time": "+1852-00-00T00:00:00Z"}}}}]
        }
        (c,) = candidates_from_search([{"id": "Q1"}], {"Q1": claims})
        assert c.death_year == 1852

    def test_unknown_value_snaks_yield_none(self):
        claims = {"P570": [{"mainsnak": {"snaktype": "somevalue"}}]}
        (c,) = candidates_from_search([{"id": "Q1"}], {"Q1": claims})
        assert c.death_year is None


class TestNameSequence:
    def test_keeps_order(self):
        assert name_sequence("Frederick Douglass Blvd") == ["frederick", "douglass", "blvd"]

    def test_drops_initials_and_particles_like_the_set_form(self):
        assert name_sequence("Grace M. Hopper") == ["grace", "hopper"]
        assert name_sequence("Ludwig van Beethoven") == ["ludwig", "beethoven"]

    def test_folds_like_the_set_form(self):
        assert name_sequence("Søren Kierkegaard") == ["soren", "kierkegaard"]
