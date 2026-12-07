"""The post-fusion automatic merge rule (person-faces, decision U9b)."""

from __future__ import annotations

import dataclasses

import pytest
from domain import auto_merge as am

JENSEN = am.Person("p-short", name="Jensen", asset_count=3, created_at="2026-11-01T00:00:00Z")
JENSEN_HUANG = am.Person(
    "p-long", name="Jensen Huang", asset_count=9, created_at="2026-10-01T00:00:00Z"
)


def _agreement(**overrides) -> am.Agreement:
    base = am.Agreement(
        card=JENSEN_HUANG,
        biometric=JENSEN,
        proposal_exists=False,
        bases=frozenset({"voice_card"}),
        hours=frozenset({"hour-1", "hour-2"}),
        name_hours=frozenset({"hour-1", "hour-2"}),
        excluded=False,
        two_cards=False,
        faces_persistent=True,
        voices_persistent=True,
    )
    return dataclasses.replace(base, **overrides)


def test_every_condition_met_merges():
    assert am.refusals(_agreement()) == []


def test_condition_1_a_dissimilar_pair_without_a_proposal_is_not_a_variant():
    other = am.Person("p-other", name="Mario Bianchi")
    assert am.NOT_VARIANT in am.refusals(_agreement(biometric=other))


def test_condition_1_an_existing_proposal_is_enough():
    other = am.Person("p-other", name="J. H.")
    assert am.NOT_VARIANT not in am.refusals(_agreement(biometric=other, proposal_exists=True))


def test_condition_1_aliases_count():
    aliased = am.Person("p-a", name="J. Huang", aliases=("Jensen Huang",))
    assert am.is_variant(JENSEN_HUANG, aliased, proposal_exists=False)


@pytest.mark.parametrize("basis", ["voice_tag", "face_voice"])
def test_condition_2_a_voice_bound_face_or_a_sentence_tag_is_not_name_evidence(basis):
    assert am.BASIS_NOT_NAME_EVIDENCE in am.refusals(_agreement(bases=frozenset({basis})))


@pytest.mark.parametrize(
    "basis", ["voice_card", "voice_confirmed", "face_identify", "face_card", "face_confirmed"]
)
def test_condition_2_name_evidence_bases(basis):
    assert am.BASIS_NOT_NAME_EVIDENCE not in am.refusals(_agreement(bases=frozenset({basis})))


def test_condition_3_one_hour_is_not_enough():
    one = frozenset({"hour-1"})
    assert am.TOO_FEW_HOURS in am.refusals(_agreement(hours=one, name_hours=one))


def test_condition_3_an_hour_with_only_a_weak_basis_does_not_count():
    # hour-1 saw voice_card, hour-2 only voice_tag: two hours, one with name evidence.
    agreement = _agreement(
        bases=frozenset({"voice_card", "voice_tag"}), name_hours=frozenset({"hour-1"})
    )
    assert am.TOO_FEW_HOURS in am.refusals(agreement)


def test_condition_3_two_name_evidence_hours_may_use_different_bases():
    agreement = _agreement(bases=frozenset({"voice_card", "face_identify"}))
    assert am.refusals(agreement) == []


def test_condition_4_match_exclusion():
    assert am.MATCH_EXCLUSION in am.refusals(_agreement(excluded=True))


def test_condition_4_human_confirmed():
    confirmed = dataclasses.replace(JENSEN, verification_state="human_confirmed")
    assert am.HUMAN_CONFIRMED in am.refusals(_agreement(biometric=confirmed))


def test_condition_4_two_cards_in_one_hour():
    assert am.TWO_CARDS in am.refusals(_agreement(two_cards=True))


@pytest.mark.parametrize(("faces", "voices"), [(False, True), (True, False), (False, False)])
def test_condition_5_both_switches_persistent(faces, voices):
    refused = am.refusals(_agreement(faces_persistent=faces, voices_persistent=voices))
    assert am.NOT_PERSISTENT in refused


def test_an_inactive_person_is_refused():
    gone = dataclasses.replace(JENSEN, active=False)
    assert am.PERSON_NOT_ACTIVE in am.refusals(_agreement(biometric=gone))


def test_survivor_has_more_assets():
    assert am.survivor(JENSEN, JENSEN_HUANG) == "p-long"
    assert am.survivor(JENSEN_HUANG, JENSEN) == "p-long"


def test_survivor_tie_on_assets_is_the_older_entity():
    a = am.Person("p-a", asset_count=4, created_at="2026-11-02T00:00:00Z")
    b = am.Person("p-b", asset_count=4, created_at="2026-11-01T00:00:00Z")
    assert am.survivor(a, b) == "p-b"
    assert am.survivor(b, a) == "p-b"


def test_survivor_full_tie_is_the_smaller_id_whatever_the_order():
    a = am.Person("p-a", asset_count=4, created_at="2026-11-01T00:00:00Z")
    b = am.Person("p-b", asset_count=4, created_at="2026-11-01T00:00:00Z")
    assert am.survivor(a, b) == am.survivor(b, a) == "p-a"


def test_a_dated_entity_wins_the_age_tie_over_an_undated_one():
    dated = am.Person("p-z", asset_count=1, created_at="2026-11-01T00:00:00Z")
    undated = am.Person("p-a", asset_count=1)
    assert am.survivor(dated, undated) == "p-z"
