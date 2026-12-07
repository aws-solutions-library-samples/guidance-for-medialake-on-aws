"""Fallback identity gates.

Every refusal case here is a REAL result a live source returned for the person's
name while this node was being built. The point of the gates is to refuse those, so
the point of these tests is to pin that they stay refused.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from identity import PersonCandidate  # noqa: E402
from matching import (  # noqa: E402
    REASON_AFTER_DEATH,
    REASON_BEFORE_BIRTH,
    REASON_GROUP,
    REASON_NAME_NOT_IN_TITLE,
    REASON_NAMED_AFTER,
    REASON_NOT_A_PORTRAIT,
    REASON_UNCORROBORATED,
    CandidateText,
    Subject,
    evaluate_match,
    year_from_text,
)

DOUGLASS = Subject(
    qid="Q215562",
    label="Frederick Douglass",
    description="American abolitionist, writer and statesman (1818–1895)",
    birth_year=1818,
    death_year=1895,
)
RIDE = Subject(
    qid="Q228786",
    label="Sally Ride",
    description="American physicist and astronaut (1951–2012)",
    birth_year=1951,
    death_year=2012,
)
CURIE = Subject(
    qid="Q7186",
    label="Marie Curie",
    description="Polish-French physicist and chemist (1867–1934)",
    birth_year=1867,
    death_year=1934,
)
TORVALDS = Subject(
    qid="Q34253",
    label="Linus Torvalds",
    description="Finnish-American software engineer, creator of Linux",
    birth_year=1969,
)
HOPPER = Subject(
    qid="Q11641",
    label="Grace Hopper",
    description="American computer scientist and United States Navy officer",
    birth_year=1906,
    death_year=1992,
)


def decide(subject, title, **kwargs):
    return evaluate_match(subject, CandidateText(title, **kwargs))


class TestRealFalsePositivesStayRefused:
    """Each one passed a plain "name is in the title" test."""

    @pytest.mark.parametrize(
        "title",
        [
            "2074 Frederick Douglass Blvd., Harlem, 2014",
            "2913 Frederick Douglass Ave., Harlem, 2009",
        ],
    )
    def test_loc_streets_named_after_him(self, title):
        assert decide(DOUGLASS, title, date_year=1880).reason == REASON_NAMED_AFTER

    def test_nasa_tribute_photographed_after_her_death(self):
        d = decide(
            RIDE,
            "Sally Ride Tribute",
            date_year=2013,
            description="NASA Administrator Chester Boland announces during a "
            "National Tribute to Sally Ride",
        )
        assert not d.accepted

    def test_nasa_tribute_is_refused_even_without_a_date(self):
        assert not decide(RIDE, "Sally Ride Tribute").accepted

    def test_nasa_crew_portrait(self):
        # Search matched her in the description; the title does not name her.
        d = decide(
            RIDE,
            "STS-7 - CREW PORTRAIT",
            description="Sally Ride and crew",
            tags=("PORTRAIT",),
            date_year=1983,
        )
        assert d.reason == REASON_NAME_NOT_IN_TITLE

    def test_europeana_rose_cultivar(self):
        # Properly CC BY-SA licensed. The licence gate would have admitted it.
        assert decide(CURIE, "Rosa 'Marie Curie ®'").reason == REASON_NAMED_AFTER

    def test_europeana_with_her_daughters(self):
        assert decide(CURIE, "Portrait of Marie Curie and her daughters, 1908").reason == (
            REASON_GROUP
        )

    def test_openverse_auditorium_named_after_him(self):
        assert (
            decide(
                TORVALDS, "Linus Torvalds Auditorium, University of Helsinki", tags=("linux",)
            ).reason
            == REASON_NAMED_AFTER
        )

    def test_openverse_photo_of_him_with_someone_else(self):
        d = decide(
            TORVALDS, "Linus Torvalds Shaves Bdale Garbee's beard for charity", tags=("linux",)
        )
        assert d.reason == REASON_GROUP

    def test_loc_abbreviated_event_photo(self):
        # "Fred." does not account for "Frederick" — conservative, and correct here:
        # it is a crowd at an event.
        d = decide(DOUGLASS, "Hon. Fred. Douglass on platform in [the] Pavilion", date_year=1892)
        assert d.reason == REASON_NAME_NOT_IN_TITLE

    def test_loc_posthumous_print(self):
        assert decide(DOUGLASS, "Frederick Douglass", date_year=1953).reason == (REASON_AFTER_DEATH)

    def test_openverse_graffiti_mural_known_only_from_its_tags(self):
        # Live record 050ac8b3… — a painted mural on a stone wall. The title reads
        # like a portrait; the tags say what it is.
        d = decide(
            TORVALDS,
            "Linux's father, Linus Torvalds portrait _DDC0300",
            tags=("art", "graffiti", "linustorvalds", "portrait", "street art", "wall"),
        )
        assert d.reason == REASON_NOT_A_PORTRAIT

    def test_openverse_painted_mural_with_only_machine_tags(self):
        # Live record 872bff7f…, same mural series, tags "adult", "indoors", "man".
        d = decide(
            TORVALDS,
            "Linux's father, Linus Torvalds painted portrait DSC_0002",
            tags=("adult", "business", "indoors", "man", "one", "people"),
        )
        assert d.reason == REASON_NOT_A_PORTRAIT

    def test_openverse_watercolour_of_other_faces_titled_with_his_quote(self):
        # Live record ebd87d04…: five sketched strangers under "This is for everyone".
        tbl = Subject(qid="Q80", label="Terence Aldridge-Lowe", birth_year=1955)
        d = decide(
            tbl,
            "Terence Aldridge-Lowe: This is for everyone.",
            tags=("acuarela", "dibujo", "drawing", "faces", "portraits", "watercolor"),
        )
        assert d.reason == REASON_NOT_A_PORTRAIT

    def test_a_museums_drawn_portrait_is_judged_by_its_title_not_refused_for_being_drawn(self):
        # The Rijksmuseum's Liebermann lithograph, accepted live via Europeana.
        einstein = Subject(qid="Q937", label="Albert Einstein", birth_year=1879, death_year=1955)
        assert decide(einstein, "Portret van Albert Einstein").accepted

    @pytest.mark.parametrize("tag", ["museum", "exhibition", "display", "costume", "event"])
    def test_ordinary_setting_tags_do_not_refuse_a_photograph(self, tag):
        # Only artwork/effigy words are trusted in tags; the rest of the title
        # vocabulary would refuse a real photo taken at a museum or in costume.
        assert decide(TORVALDS, "Linus Torvalds portrait", tags=("linux", tag)).accepted

    def test_europeana_soviet_postage_stamp_in_swedish(self):
        # Live, accepted on the life years in its caption before the non-English
        # vocabulary existed. Title verbatim from the record (trimmed).
        nansen = Subject(qid="Q72292", label="Fridtjof Nansen", birth_year=1861, death_year=1930)
        title = (
            "Frimärke ur Gösta Bodmans filatelistiska motivsamling, påbörjad 1950. "
            "Frimärke från Ryssland, 1961. Motiv av (t.h.): Norrpolarfartyget, skonaren "
            "FRAM Hundsläde. (t.v.): Norska polarfararen Fridtjof Nansen: 1861-1930."
        )
        assert decide(nansen, title).reason == REASON_NOT_A_PORTRAIT

    @pytest.mark.parametrize(
        "title",
        [
            "Fridtjof Nansen-bysten i Universitetshagen.",  # live Europeana
            "Bust of Fridtjof Nansen",
            "Briefmarke Fridtjof Nansen",
            "Gravsten, Fridtjof Nansen, Polhøgda",
            "Medaille Fridtjof Nansen",
        ],
    )
    def test_busts_stamps_graves_and_medals_in_any_catalogue_language(self, title):
        nansen = Subject(qid="Q72292", label="Fridtjof Nansen", birth_year=1861, death_year=1930)
        assert decide(nansen, f"{title} portrait").reason == REASON_NOT_A_PORTRAIT


class TestRealPortraitsAreAccepted:
    def test_loc_portrait(self):
        d = decide(
            DOUGLASS,
            "[Frederick Douglass, head-and-shoulders portrait, facing right]",
            date_year=1870,
        )
        assert d.accepted and "portrait_term" in d.corroboration

    def test_nasa_portrait_with_inverted_name(self):
        # NASA files every astronaut's SOLO portrait under the keyword ASTRONAUTS.
        # Reading tags as captions refused this on the first live run.
        d = decide(
            RIDE, "Portrait - Ride, Sally K.", tags=("ASTRONAUTS", "PORTRAIT"), date_year=1984
        )
        assert d.accepted

    def test_europeana_portrait_with_life_years(self):
        d = decide(
            CURIE, "Portrait of Marie Curie [1867 - 1934], Polish chemist, wife of Pierre Curie"
        )
        assert d.accepted
        assert {"life_years", "portrait_term", "description_terms"} <= set(d.corroboration)

    def test_openverse_event_photo_with_corroborating_tag(self):
        assert decide(
            TORVALDS, "LinuxCon Europe Linus Torvalds 03 (cropped)", tags=("linux",)
        ).accepted

    def test_institutional_words_do_not_read_as_another_person(self):
        assert decide(HOPPER, "Grace Hopper, United States Navy, portrait").accepted

    @pytest.mark.parametrize(
        "title",
        [
            "Frederick Douglass, bust portrait, facing right",
            "Frederick Douglass, bust-length portrait",
            "Portrait de Frederick Douglass en buste",
            "Retrato de busto de Frederick Douglass",
        ],
    )
    def test_bust_as_photographic_framing_is_not_a_sculpture(self, title):
        assert decide(DOUGLASS, title, date_year=1870).accepted

    def test_a_portrait_bust_is_a_sculpture(self):
        assert decide(DOUGLASS, "Portrait bust of Frederick Douglass").reason == (
            REASON_NOT_A_PORTRAIT
        )


class TestCorroborationIsRequired:
    def test_the_name_alone_is_never_enough(self):
        assert decide(TORVALDS, "Linus Torvalds", tags=("daffy",)).reason == (REASON_UNCORROBORATED)

    def test_authority_corroborates_and_scores_highest(self):
        d = decide(DOUGLASS, "Frederick Douglass", date_year=1870, authority_match=True)
        assert d.accepted and d.corroboration[0] == "authority" and d.score >= 4

    def test_authority_waives_the_title_requirement(self):
        d = decide(DOUGLASS, "Albumen silver print", date_year=1876, authority_match=True)
        assert d.accepted

    def test_authority_does_not_waive_the_other_gates(self):
        assert (
            decide(
                DOUGLASS, "Frederick Douglass statue", date_year=1880, authority_match=True
            ).reason
            == REASON_NAMED_AFTER
        )
        assert (
            decide(DOUGLASS, "Frederick Douglass", date_year=1990, authority_match=True).reason
            == REASON_AFTER_DEATH
        )

    def test_description_terms_exclude_nationality(self):
        # "American" says nothing about WHICH American.
        assert "american" not in HOPPER.description_terms()
        assert "computer" in HOPPER.description_terms()

    def test_description_terms_exclude_the_name_itself(self):
        assert "hopper" not in HOPPER.description_terms()

    def test_better_evidence_scores_higher(self):
        weak = decide(DOUGLASS, "Frederick Douglass portrait", date_year=1870)
        strong = decide(
            DOUGLASS, "Frederick Douglass portrait", date_year=1870, authority_match=True
        )
        assert strong.score > weak.score


class TestGates:
    def test_comma_breaks_adjacency(self):
        # "Ada Lovelace, day dress" is not "Ada Lovelace Day".
        assert decide(CURIE, "Portrait of Marie Curie, day dress, 1911").accepted

    def test_vessel_prefix(self):
        assert decide(HOPPER, "USS Grace Hopper at sea", tags=("navy",)).reason == (
            REASON_NAMED_AFTER
        )

    def test_trademark_sign(self):
        assert decide(CURIE, "Marie Curie™ perfume, 1920").reason == REASON_NAMED_AFTER

    @pytest.mark.parametrize(
        "title",
        [
            "Frederick Douglass (left) with a visitor",
            "Group of abolitionists including Frederick Douglass",
            "Frederick Douglass family",
        ],
    )
    def test_groups(self, title):
        assert decide(DOUGLASS, title, date_year=1880).reason == REASON_GROUP

    def test_a_joined_name_made_of_the_subjects_own_words_is_still_another_person(self):
        # Wikidata lists "Madame Pierre Curie" among Marie Curie's aliases, so every
        # word of "Pierre Curie" is one of HER name words. Found live on Europeana:
        # this double portrait passed every gate and would have become her key art.
        curie = Subject(
            qid="Q7186",
            label="Marie Curie",
            aliases=("Madame Pierre Curie", "Maria Skłodowska-Curie"),
            description="Polish-French physicist and chemist (1867–1934)",
            birth_year=1867,
            death_year=1934,
        )
        assert decide(curie, "Portraits of Marie Curie and Pierre Curie").reason == REASON_GROUP
        # Her own names joined by "and" / "with" are still her.
        assert decide(
            curie, "Portrait of Marie Curie [1867 - 1934], Polish chemist, wife of Pierre Curie"
        ).accepted

    def test_left_to_right_in_the_description(self):
        d = decide(
            DOUGLASS,
            "Frederick Douglass portrait",
            date_year=1880,
            description="Left to right: Frederick Douglass, John Brown",
        )
        assert d.reason == REASON_GROUP

    def test_lowercase_after_and_is_not_a_person(self):
        assert decide(
            DOUGLASS, "Frederick Douglass, orator and statesman, portrait", date_year=1880
        ).accepted

    @pytest.mark.parametrize(
        "title",
        [
            "Wax figure of Linus Torvalds at Madame Tussauds",
            "Linus Torvalds cosplay",
            "Linus Torvalds caricature",
        ],
    )
    def test_not_a_portrait(self, title):
        assert decide(TORVALDS, title, tags=("linux",)).reason in (
            REASON_NOT_A_PORTRAIT,
            REASON_NAMED_AFTER,
        )

    def test_an_actor_playing_them(self):
        assert (
            decide(DOUGLASS, "Actor as Frederick Douglass, portrait", date_year=1880).reason
            == REASON_NOT_A_PORTRAIT
        )

    def test_before_birth(self):
        assert decide(DOUGLASS, "Frederick Douglass portrait", date_year=1800).reason == (
            REASON_BEFORE_BIRTH
        )

    def test_one_year_of_grace_after_death(self):
        assert decide(DOUGLASS, "Frederick Douglass portrait", date_year=1896).accepted

    def test_a_living_person_has_no_upper_bound(self):
        assert decide(TORVALDS, "Linus Torvalds portrait", date_year=2024).accepted

    def test_an_alias_satisfies_the_title_gate(self):
        subject = Subject(
            qid="Q1",
            label="Stella Garnier",
            aliases=("Lady Zora",),
            description="singer",
            birth_year=1986,
        )
        assert decide(subject, "Lady Zora, portrait").accepted


class TestSubject:
    def test_built_from_a_resolved_candidate(self):
        c = PersonCandidate(
            qid="Q11641",
            label="Grace Hopper",
            aliases=("Amazing Grace",),
            description="computer scientist",
            birth_year=1906,
            death_year=1992,
            lcnaf_id="n83175996",
        )
        s = Subject.from_candidate(c)
        assert s.subject_id == "wikidata:Q11641"
        assert s.names == ("Grace Hopper", "Amazing Grace")
        assert s.lcnaf_id == "n83175996"

    def test_search_name_is_the_label_never_the_entity_name(self):
        # A stated QID may disagree with the entity's own name — that is its point —
        # so the entity name must never become a search term.
        s = Subject(qid="Q7259", label="Ada Lovelace")
        assert s.search_name == "Ada Lovelace"


class TestYearFromText:
    @pytest.mark.parametrize(
        "value,year",
        [
            ("1868-01", 1868),
            ("[1884]", 1884),
            ("[1953 or 1954]", 1953),
            ("2013-05-20T00:00:00Z", 2013),
            (["1911"], 1911),
            ({"displayDate": "ca. 1870"}, 1870),
            ("undated", None),
            (None, None),
            ("No. 12345", None),
        ],
    )
    def test_reads_the_first_plausible_year(self, value, year):
        assert year_from_text(value) == year
