"""reconcile-live-partition 1.6.0: one decision point (person-faces)."""

from __future__ import annotations

import itertools

import precedence as pr
import pytest
import reconcile as r
import voice as v

#: One kind of evidence per row, each naming its own person.
ROW_EVIDENCE = {
    1: {"human": "p-human"},
    2: {"card_name": "Card Name", "card_person": "p-card"},
    3: {"voice_cluster_person": "p-both", "face_person": "p-both", "face_basis": "identify"},
    4: {"voice_cluster_person": "p-voice"},
    5: {"face_person": "p-face", "face_basis": "identify"},
    6: {"voice_tag_person": "p-tag"},
    7: {"spoken_name": "Spoken Name"},
}
SOURCES = {
    1: "human",
    2: "name_card",
    3: "voice_face_match",
    4: "voice_match",
    5: "face_match",
    6: "voice_match",
    7: "transcript_inference",
}


EXCEPTIONS = ((4, 5), (4, 6), (3, 6))


def _ev(**fields) -> pr.PersonEvidence:
    return pr.PersonEvidence(speaker="H1", **fields)


@pytest.mark.parametrize("row", sorted(ROW_EVIDENCE))
def test_each_row_alone_decides(row):
    decision = pr.decide_person(_ev(**ROW_EVIDENCE[row]))
    assert decision.row == row
    assert decision.name_source == SOURCES[row]
    assert bool(decision.person_id) == (row != 7)


def _compatible(a: int, b: int) -> bool:
    # Rows 3, 4 and 5 share their fields; the pairs that overlap are covered separately.
    return not ({a, b} & {3} and {a, b} & {4, 5})


@pytest.mark.parametrize(
    ("high", "low"),
    [p for p in itertools.combinations(sorted(ROW_EVIDENCE), 2) if _compatible(*p)],
)
def test_the_higher_row_wins_every_pair(high, low):
    evidence = {**ROW_EVIDENCE[low], **ROW_EVIDENCE[high]}
    decision = pr.decide_person(_ev(**evidence))
    # Rows 4 and 5, or 4 and 6 (row 3 holds a voice cluster too), naming different people
    # use neither (exceptions below).
    if (high, low) in EXCEPTIONS:
        # The exception pairs carry biometric evidence only: no spoken name, so nobody.
        assert decision.row == 0
        assert not decision.person_id and not decision.name
        return
    assert decision.row == high, (high, low)
    assert decision.name_source == SOURCES[high]


@pytest.mark.parametrize(
    ("high", "low"),
    [p for p in itertools.combinations(sorted(ROW_EVIDENCE), 2) if _compatible(*p)],
)
def test_a_lower_row_naming_someone_else_is_a_conflict(high, low):
    evidence = {**ROW_EVIDENCE[low], **ROW_EVIDENCE[high]}
    decision = pr.decide_person(_ev(**evidence))
    if (high, low) in EXCEPTIONS:
        return
    winner = decision.person_id
    lower = {1: "p-human", 2: "p-card", 3: "p-both", 4: "p-voice", 5: "p-face", 6: "p-tag"}.get(low)
    if winner and lower and lower != winner:
        assert (winner, lower) in decision.conflicts or (lower, winner) in decision.conflicts


def test_exception_voice_cluster_and_face_disagree_falls_to_the_spoken_name():
    decision = pr.decide_person(
        _ev(
            voice_cluster_person="p-voice",
            face_person="p-face",
            face_basis="identify",
            spoken_name="Spoken Name",
        )  # fmt: skip
    )
    assert decision.row == 7 and decision.name_source == "transcript_inference"
    assert decision.person_id == ""
    assert decision.biometric_disagreement
    assert decision.conflicts == [("p-voice", "p-face")]


def test_exception_voice_cluster_and_tag_disagree_falls_to_the_spoken_name():
    decision = pr.decide_person(
        _ev(voice_cluster_person="p-voice", voice_tag_person="p-tag", spoken_name="Spoken")
    )
    assert decision.row == 7
    assert decision.conflicts == [("p-voice", "p-tag")]


def test_exception_does_not_touch_a_card():
    decision = pr.decide_person(
        _ev(
            card_name="Card",
            card_person="p-card",
            voice_cluster_person="p-voice",
            face_person="p-face",
            face_basis="identify",
        )  # fmt: skip
    )
    assert decision.row == 2 and decision.person_id == "p-card"
    assert ("p-card", "p-voice") in decision.conflicts
    assert ("p-card", "p-face") in decision.conflicts
    # Disagreeing biometrics are not an agreement for the automatic merge.
    assert decision.agreements == []


def test_a_voice_bound_face_never_names_the_speaker():
    decision = pr.decide_person(_ev(face_person="p-face", face_basis="cluster_voice"))
    assert decision.row == 0 and decision.person_id == ""


def test_a_voice_bound_face_never_supports_row_3():
    decision = pr.decide_person(
        _ev(voice_cluster_person="p-voice", face_person="p-voice", face_basis="cluster_voice")
    )
    assert decision.row == 4 and decision.name_source == "voice_match"


@pytest.mark.parametrize("basis", ["identify", "cluster_card", "cluster_confirmed", "human"])
def test_name_grade_face_bases(basis):
    assert pr.decide_person(_ev(face_person="p-face", face_basis=basis)).row == 5


def test_an_unresolved_card_still_decides_without_a_person():
    decision = pr.decide_person(_ev(card_name="New Guest", voice_cluster_person="p-voice"))
    assert decision.row == 2 and decision.person_id == "" and decision.name == "New Guest"


def test_card_and_voice_cluster_naming_two_people_is_an_agreement():
    decision = pr.decide_person(
        _ev(
            card_name="Jensen Huang",
            card_person="p-long",
            voice_cluster_person="p-short",
            voice_cluster_via="card",
        )  # fmt: skip
    )
    assert decision.agreements == [("p-long", "p-short", "voice_card")]


def test_card_and_face_naming_two_people_is_an_agreement():
    decision = pr.decide_person(
        _ev(
            card_name="Jensen Huang",
            card_person="p-long",
            face_person="p-short",
            face_basis="cluster_confirmed",
        )  # fmt: skip
    )
    assert decision.agreements == [("p-long", "p-short", "face_confirmed")]


def test_a_human_decision_is_never_an_agreement():
    decision = pr.decide_person(
        _ev(human="p-long", card_name="Jensen", card_person="p-long", voice_cluster_person="p-x")
    )
    assert decision.agreements == []


# ---------------------------------------------------------------- on screen


def test_on_screen_a_human_decision_overrides_the_faces_branch():
    verdict = pr.decide_onscreen("F1", {"personId": "p-a", "nameSource": "collection_match"},
                                 human="p-b")  # fmt: skip
    assert (verdict.person_id, verdict.name_source, verdict.overrides) == ("p-b", "human", "p-a")


def test_on_screen_a_card_pair_resolved_now_names_the_face():
    verdict = pr.decide_onscreen("F1", {"label": "Face 3", "nameSource": "machine_recurrence"},
                                 card_person="p-card")  # fmt: skip
    assert (verdict.person_id, verdict.name_source, verdict.overrides) == (
        "p-card",
        "name_card",
        "",
    )


def test_on_screen_otherwise_the_faces_branch_decides():
    verdict = pr.decide_onscreen("F2", {"label": "Face 7", "nameSource": "machine_recurrence"})
    assert verdict.as_record() == {"nameSource": "machine_recurrence", "label": "Face 7"}


# ---------------------------------------------------------------- the hour


VOICE_AID = "a" * 16
FACE_AID = "b" * 16


def _hour(**speakers) -> dict:
    return {
        "hour_asset_id": "hour-1",
        "speakers": speakers,
        "segments": [],
        "voice": v.blank_voice(),
        "resolved": {"person:jensen huang": "p-long"},
    }


def _fusion(**fields) -> dict:
    return {
        "voice_assignment_id": VOICE_AID,
        "face_assignment_id": FACE_AID,
        "voice_labels": {},
        "persons": {},
        "humans": {},
        "speaker_faces": {},
        "face_people": {},
        "card_pairs": [],
        **fields,
    }


def test_apply_fusion_stores_the_decision_and_participants_read_it():
    import live as lv

    state = _hour(H1={"name": None}, H2={"name": "Jensen Huang", "name_source": "own_turn"})
    out = r.apply_fusion(
        state,
        _fusion(
            voice_labels={"H1": {"personId": "p-voice", "personName": "Dana", "boundVia": "card"}},
            speaker_faces={"H2": {"faceId": "F1", "basis": "identify", "personId": "p-face"}},
            face_people={
                "F1": {"personId": "p-face", "nameSource": "collection_match", "basis": "identify"}
            },
        ),  # fmt: skip
    )
    assert state["speakers"]["H1"]["decided"]["person_id"] == "p-voice"
    assert state["speakers"]["H1"]["decided"]["name_source"] == "voice_match"
    assert state["speakers"]["H2"]["decided"]["person_id"] == "p-long"
    assert lv.participant_id(state, {"speaker_id": "H1", "name": "Someone Else"}) == "p-voice"
    # The card (p-long) and the face (p-face) disagree: one conflict, under S2.
    assert [(c["subject"], sorted(c["personIds"])) for c in out["conflicts"]] == [
        ("S2", ["p-face", "p-long"])
    ]
    assert out["agreements"] == [
        {"cardPersonId": "p-long", "biometricPersonId": "p-face", "basis": "face_identify",
         "subject": "S2"}
    ]  # fmt: skip


def test_apply_fusion_reads_human_decisions_under_s_subjects():
    state = _hour(H3={"name": "Spoken", "name_source": "transcript"})
    r.apply_fusion(state, _fusion(humans={"S3": "p-human"}))
    assert state["speakers"]["H3"]["decided"] == {
        "name_source": "human", "row": 1, "person_id": "p-human"
    }  # fmt: skip


def test_a_deleted_person_names_nobody():
    state = _hour(H1={"name": None})
    r.apply_fusion(
        state,
        _fusion(
            voice_labels={"H1": {"personId": "p-gone"}},
            persons={"p-gone": {"status": "erased"}},
        ),
    )
    assert "person_id" not in state["speakers"]["H1"]["decided"]


def test_sent_keys_are_not_raised_again():
    state = _hour(H1={"name": None})
    fusion = _fusion(
        voice_labels={"H1": {"personId": "p-voice"}},
        speaker_faces={"H1": {"faceId": "F1", "basis": "identify", "personId": "p-face"}},
        face_people={"F1": {"personId": "p-face", "basis": "identify"}},
    )
    first = r.apply_fusion(state, fusion)
    assert len(first["conflicts"]) == 1
    r.remember_raised(state, [r.conflict_key(c) for c in first["conflicts"]], [])
    assert r.apply_fusion(state, fusion)["conflicts"] == []


def test_a_degraded_read_keeps_the_earlier_decision():
    state = _hour(H1={"name": None, "decided": {"person_id": "p-old", "row": 4}})
    out = r.apply_fusion(state, {"degraded": "read_503"})
    assert out["status"] == "degraded"
    assert state["speakers"]["H1"]["decided"]["person_id"] == "p-old"


def test_both_voice_stores_enter_the_record():
    state = _hour(H1={"name": None})
    state["voice"]["tags"]["H1"] = {"entity_id": "p-tag", "name": "Tag", "via": "voice_match"}
    found = v.stores(state, "H1", {"personId": "p-cluster", "boundVia": "confirmed"})
    assert found["tag_person"] == "p-tag" and found["cluster_person"] == "p-cluster"
    assert found["cluster_via"] == "confirmed"
    r.apply_fusion(state, _fusion(voice_labels={"H1": {"personId": "p-cluster"}}))
    # The two stores disagree: neither names the speaker.
    assert "person_id" not in state["speakers"]["H1"]["decided"]


def test_decide_mode_queues_the_writes_until_they_are_sent():
    state = _hour(H1={"name": None})
    fusion = _fusion(
        voice_labels={"H1": {"personId": "p-voice"}},
        speaker_faces={"H1": {"faceId": "F1", "basis": "identify", "personId": "p-face"}},
        face_people={"F1": {"personId": "p-face", "basis": "identify"}},
    )
    r.apply_fusion(state, fusion, queue=True)
    pending = r.pending_writes(state)
    assert len(pending["conflicts"]) == 1
    # A second run before the send queues nothing twice.
    r.apply_fusion(state, fusion, queue=True)
    assert len(r.pending_writes(state)["conflicts"]) == 1
    r.remember_raised(state, [r.conflict_key(c) for c in pending["conflicts"]], [])
    assert r.pending_writes(state)["conflicts"] == []


def test_shadow_queues_nothing():
    state = _hour(H1={"name": None})
    fusion = _fusion(
        voice_labels={"H1": {"personId": "p-voice"}},
        speaker_faces={"H1": {"faceId": "F1", "basis": "identify", "personId": "p-face"}},
        face_people={"F1": {"personId": "p-face", "basis": "identify"}},
    )
    r.apply_fusion(state, fusion)
    assert r.pending_writes(state)["conflicts"] == []


def test_a_reviewer_decision_re_points_written_links_and_outranks_a_late_card():
    import live as lv

    state = _hour(H1={"name": "Card Name", "name_source": "own_turn",
                      "decided": {"person_id": "p-human", "row": 1, "name_source": "human"}})  # fmt: skip
    state["resolved"]["person:card name"] = "p-card"
    segment = {
        "seq": 1, "start_ms": 0, "end_ms": 60_000,
        "participants": [{"speaker_id": "H1", "name": "Spoken", "name_source": "transcript"}],
        "entity": {"minted": True, "mint_key": "live-interview:hour-1:1",
                   "participants": {"H1": "p-old"}},
    }  # fmt: skip
    changes = lv.late_card_changes(state, [segment], tenant_id="t-1", card_sources=v.CARD_SOURCES)
    kinds = [kind for kind, _ in changes]
    assert kinds == ["retract_mention", "set_participants"]
    assert changes[1][1]["links"][0]["to"] == {"entityId": "p-human"}
    assert segment["entity"]["participants"]["H1"] == "p-human"


def test_a_reviewer_decision_links_a_speaker_the_interview_had_no_person_for():
    import live as lv

    state = _hour(H1={"decided": {"person_id": "p-human", "row": 1, "name_source": "human"}})
    state["mentions"] = {"p-human": [{"mint_key": "live-interview:hour-0:1", "startTime": 0}]}
    segment = {
        "seq": 1, "start_ms": 0, "end_ms": 60_000,
        "participants": [{"speaker_id": "H1", "name": "Spoken", "name_source": "transcript"}],
        "entity": {"minted": True, "mint_key": "live-interview:hour-1:1", "participants": {}},
    }  # fmt: skip
    changes = lv.late_card_changes(state, [segment], tenant_id="t-1", card_sources=v.CARD_SOURCES)
    # No earlier person to retract; the earlier mention of the person goes; links are written.
    assert [kind for kind, _ in changes] == ["retract_mention", "set_participants"]
    assert changes[0][1]["links"][0]["relationshipType"] == "mentions"
    assert segment["entity"]["participants"]["H1"] == "p-human"


def test_a_full_queue_keeps_the_writes_it_holds():
    held = [{"scopeAssignmentId": "a", "subject": f"S{i}", "personIds": ["p", "q"]}
            for i in range(r.MAX_PENDING)]  # fmt: skip
    new = [{"scopeAssignmentId": "a", "subject": "S-new", "personIds": ["p", "q"]}]
    queue, overflow = r._enqueue(held, new, r.conflict_key)
    assert queue == held
    assert overflow == 1


def test_a_new_card_does_not_inherit_the_previous_names_person():
    state = _hour(H1={"name": "Lee", "name_source": "own_turn", "entity_id": "p-dana"})
    state["voice"]["tags"]["H1"] = {"entity_id": "p-dana", "name": "Dana", "via": "card"}
    r.apply_fusion(state, _fusion())
    assert state["speakers"]["H1"]["decided"].get("person_id") in (None, "")


def test_an_erased_cards_name_names_nobody():
    import live as lv

    state = _hour(H1={"name": "Jensen Huang", "name_source": "own_turn"})
    r.apply_fusion(state, _fusion(persons={"p-long": {"status": "erased"}}))
    decided = state["speakers"]["H1"]["decided"]
    assert not decided.get("person_id") and not decided.get("name")
    # The participant's name fallback does not reach the erased person either.
    participant = {"speaker_id": "H1", "name": "Jensen Huang"}
    assert lv.participant_id(state, participant) == ""


def test_no_voiceprint_is_stored_for_a_speaker_a_reviewer_named_otherwise():
    state = _hour(H1={"decided": {"person_id": "p-human", "row": 1}})
    state["voice"]["tags"]["H1"] = {"entity_id": "p-card", "name": "Card", "via": "card"}
    assert r._human_overrides(state) == {"H1"}
    state["speakers"]["H1"]["decided"]["person_id"] = "p-card"
    assert r._human_overrides(state) == set()
