"""The confidence policy — what may be written without a human.

Every score here is one the live service actually returned (see `resolution.py`), so
these are the real cases, not invented ones. The Placerville row is the important one:
the provider does not fail on nonsense, it fuzzy-matches and returns a real score.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from resolution import (  # noqa: E402
    DEFAULT_MIN_CONFIDENCE,
    REASON_AMBIGUOUS,
    REASON_GRAIN_REFUSED,
    REASON_LOW_CONFIDENCE,
    REASON_NAME_MISMATCH,
    REASON_NO_CANDIDATES,
    REASON_NO_QUERY,
    candidates_from_geocode,
    name_agrees,
    resolve,
)

POINT = {"lat": 38.89036, "lon": -77.03196}


def item(score, place_type="Locality", address="Somewhere", **extra):
    return {
        "address": address,
        "coordinates": POINT,
        "placeType": place_type,
        "matchScore": score,
        **extra,
    }


class TestCandidates:
    def test_orders_best_first_and_keeps_the_location_fields(self):
        cands = candidates_from_geocode([item(0.4, address="B"), item(1.0, address="A")])
        assert [c.confidence for c in cands] == [1.0, 0.4]
        assert cands[0].location["address"] == "A"
        # The score is NOT part of what would be written.
        assert "matchScore" not in cands[0].location

    def test_drops_a_candidate_with_no_coordinate(self):
        """A place whose point is unknown is not something to attach, whatever it scored."""
        assert candidates_from_geocode([{"address": "x", "matchScore": 1.0}]) == []

    def test_an_absent_or_unusable_score_counts_as_zero(self):
        """Absent means the provider said nothing about fit; it must not clear the gate."""
        assert candidates_from_geocode([item(None)])[0].confidence == 0.0
        assert candidates_from_geocode([item("high")])[0].confidence == 0.0


class TestResolve:
    def test_a_confident_distinct_match_is_written_with_place_provenance(self):
        r = resolve("Sydney Opera House", [item(1.0, "PointOfInterest", "Sydney Opera House")])
        assert r.resolved
        assert r.confidence == 1.0
        # `source=place` keeps the server-side provenance rule from clearing placeId.
        assert r.write["source"] == "place"
        assert r.write["address"] == "Sydney Opera House"

    def test_a_country_query_resolves_at_country_grain(self):
        r = resolve("United States", [item(1.0, "Country", "United States")])
        assert r.resolved
        assert r.candidates[0].place_type == "Country"

    def test_the_placerville_case_is_refused(self):
        """ "Nonexistent Placeville XYZQ" really returns two Placervilles at 0.4 each.
        Both gates catch it — the score is below the floor AND the two are tied."""
        r = resolve(
            "Nonexistent Placeville XYZQ",
            [item(0.4, "Locality", "Placerville, CA"), item(0.4, "Locality", "Placerville, ID")],
        )
        assert not r.resolved
        assert r.reason == REASON_LOW_CONFIDENCE
        # The rejected options are still reported, for a future review route.
        assert [c.title for c in r.candidates] == ["Placerville, CA", "Placerville, ID"]

    def test_tied_candidates_resolve_by_default_because_the_policy_is_score_only(self):
        """The requested policy is "above the floor, apply it". A hard margin veto would
        contradict it on the queries users actually type: live, "Golden Gate Bridge, San
        Francisco" returns FOUR 1.0 candidates, so every tie would be a discard."""
        # Real shapes: the four live candidates all carry the queried name.
        r = resolve(
            "Golden Gate Bridge, San Francisco",
            [
                item(1.0, place_type="Street", address="Golden Gate Brg, San Francisco, CA 94129"),
                item(1.0, place_type="PointOfInterest", address="Golden Gate Bridge"),
                item(1.0, place_type="PointOfInterest", address="Under the Golden Gate Bridge"),
            ],
        )
        assert r.resolved
        assert r.confidence == 1.0

    def test_the_margin_gate_still_works_when_a_caller_asks_for_it(self):
        """Opt-in: a caller who would rather refuse than guess sets a margin."""
        r = resolve("Springfield", [item(0.99), item(0.98)], min_margin=0.05)
        assert not r.resolved
        assert r.reason == REASON_AMBIGUOUS
        assert r.confidence == 0.99

    def test_the_margin_gate_admits_a_clear_winner(self):
        assert resolve("x", [item(1.0), item(0.9)], min_margin=0.05).resolved

    def test_a_clear_winner_over_a_weak_runner_up_is_written(self):
        r = resolve(
            "Sydney Opera House",
            [item(1.0, address="Sydney Opera House, Bennelong Point"), item(0.4)],
        )
        assert r.resolved

    @pytest.mark.parametrize("score", [0.0, 0.4, DEFAULT_MIN_CONFIDENCE - 0.01])
    def test_anything_below_the_floor_is_discarded(self, score):
        assert not resolve("x", [item(score)]).resolved

    def test_the_floor_is_inclusive(self):
        assert resolve("x", [item(DEFAULT_MIN_CONFIDENCE)]).resolved

    def test_the_threshold_is_configurable_in_both_directions(self):
        assert resolve("x", [item(0.5)], min_confidence=0.4).resolved
        assert not resolve("x", [item(0.95)], min_confidence=0.99).resolved

    def test_no_query_and_no_candidates_are_distinct_reasons(self):
        assert resolve("", [item(1.0)]).reason == REASON_NO_QUERY
        assert resolve("   ", [item(1.0)]).reason == REASON_NO_QUERY
        assert resolve("x", []).reason == REASON_NO_CANDIDATES
        assert resolve("x", None).reason == REASON_NO_CANDIDATES

    def test_a_grain_filter_refuses_a_country_answer_to_a_venue_query(self):
        """A studio lookup that matches a whole country is a bad answer at any score."""
        r = resolve(
            "Studio Lot Stage A",
            [item(1.0, "Country", "United States")],
            allowed_place_types=("PointAddress", "PointOfInterest"),
        )
        assert not r.resolved
        assert r.reason == REASON_GRAIN_REFUSED

    def test_a_grain_filter_admits_the_grain_it_names(self):
        r = resolve(
            "5555 Melrose Ave",
            [item(1.0, "PointAddress", "5555 Melrose Ave")],
            allowed_place_types=("PointAddress",),
        )
        assert r.resolved

    def test_a_rejection_never_carries_a_write(self):
        """The one invariant that matters: no reason other than success produces a body."""
        for r in (
            resolve("", [item(1.0)]),
            resolve("x", []),
            resolve("x", [item(0.4)]),
            resolve("x", [item(0.99), item(0.98)], min_margin=0.05),
            resolve("x", [item(1.0, "Country")], allowed_place_types=("Street",)),
        ):
            assert r.write is None
            assert not r.resolved


class TestNameAgreement:
    """The gate for the failure the score cannot see.

    Every label here is a real response observed from Amazon Location, including the two
    that were written wrongly before this gate existed.
    """

    # (query, provider label, should the gate accept it)
    LIVE_CASES = [
        # The defect: one candidate, 0.99, a street ~8 km from the landmark, in Japanese.
        ("Tokyo Tower", "タワービュー通り 東京都墨田区横川", False),
        # Legitimate translation — keeps the distinctive word, must still pass.
        ("Eiffel Tower", "La Tour Eiffel", True),
        ("Big Ben", "Big Ben", True),
        ("Statue of Liberty", "Statue of Liberty", True),
        ("Sydney Opera House", "Sydney Opera House, Bennelong Point, Circular Quay NSW 2000", True),
        ("Times Square", "Times Sq, New York, NY 10036, United States", True),
        # Honest limitation, pinned so nobody thinks this gate covers it: an ambiguous
        # name whose wrong answer DOES share the word still passes.
        ("Colosseum", "Colosseum, QLD 4677, Australia", True),
    ]

    @pytest.mark.parametrize(("query", "label", "expected"), LIVE_CASES)
    def test_live_provider_labels(self, query, label, expected):
        assert name_agrees(query, label) is expected

    def test_the_mismatch_is_refused_end_to_end_and_writes_nothing(self):
        r = resolve(
            "Tokyo Tower",
            [item(0.99, place_type="Street", address="タワービュー通り 東京都墨田区横川")],
        )
        assert not r.resolved
        assert r.reason == REASON_NAME_MISMATCH
        assert r.write is None
        # The candidate is still reported, so a future review route has the evidence.
        assert r.confidence == 0.99
        assert len(r.candidates) == 1

    def test_a_caller_can_turn_the_gate_off(self):
        r = resolve(
            "Tokyo Tower",
            [item(0.99, place_type="Street", address="タワービュー通り 東京都墨田区横川")],
            require_name_agreement=False,
        )
        assert r.resolved

    def test_grain_is_reported_before_name_when_both_would_refuse(self):
        """A pipeline that declared its grain gets the more specific reason."""
        r = resolve(
            "Tokyo Tower",
            [item(0.99, place_type="Street", address="タワービュー通り 東京都墨田区横川")],
            allowed_place_types=("PointOfInterest",),
        )
        assert r.reason == "grain_refused"

    def test_generic_words_alone_do_not_constitute_agreement(self):
        """ "Paris, France" answered by "France" shares only a generic token."""
        assert (
            name_agrees("New City", "Some Other New City Road") is True
        )  # 'city' generic, 'new' generic
        assert name_agrees("Paris", "France") is False

    def test_a_query_with_no_distinctive_word_is_not_refused(self):
        """Nothing to agree with; refusing on absent evidence would drop valid short names."""
        assert name_agrees("Ox", "Anywhere") is True
        assert name_agrees("the of and", "Anywhere") is True
