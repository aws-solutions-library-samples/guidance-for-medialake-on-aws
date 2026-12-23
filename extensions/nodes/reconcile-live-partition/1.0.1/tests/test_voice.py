"""reconcile-live-partition 1.1.0: hour speakers, voice tags, proposals and stored voiceprints."""

from __future__ import annotations

import copy

import pytest
import reconcile as r
import voice as v

HOUR = "hour-1"
CFG = dict(v.DEFAULTS)


def _cand(entity_id: str, votes: int, score: float, name: str = "Dana Reyes") -> dict:
    return {"entity_id": entity_id, "name": name, "votes": votes, "mean_score": score}


def _state(**speakers) -> dict:
    return {"hour_asset_id": HOUR, "speakers": speakers, "segments": [], "voice": v.blank_voice()}


# ---------------------------------------------------------------------------- safeguards


def test_a_clear_match_is_tagged_by_voice():
    state = _state(H2={"name": None})
    out = v.tag_voices(state, [{"speaker_id": "H2", "candidates": [_cand("p-1", 3, 0.9)]}], {}, CFG)
    assert out["tagged"] == ["H2"] and out["proposed"] == []
    assert state["voice"]["tags"]["H2"]["via"] == "voice_match"
    assert state["speakers"]["H2"]["name"] == "Dana Reyes"
    assert state["speakers"]["H2"]["name_source"] == "voice_match"


@pytest.mark.parametrize(
    ("candidates", "reason"),
    [
        ([_cand("p-1", 3, 0.83)], "below_tag_score"),  # safeguard 1
        ([_cand("p-1", 3, 0.9), _cand("p-2", 2, 0.87, "Lee")], "runner_up_close"),  # 2
    ],
)
def test_each_score_safeguard_refuses_a_tag_and_proposes(candidates, reason):
    state = _state(H2={})
    out = v.tag_voices(state, [{"speaker_id": "H2", "candidates": candidates}], {}, CFG)
    assert out["tagged"] == [] and out["proposed"][0]["reason"] == reason
    assert state["voice"]["proposals"][0]["entity_id"] == "p-1"
    assert "H2" not in state["voice"]["tags"]


def test_below_the_proposal_floor_nothing_is_proposed():
    state = _state(H2={})
    out = v.tag_voices(
        state, [{"speaker_id": "H2", "candidates": [_cand("p-1", 1, 0.95)]}], {}, CFG
    )
    assert out == {"tagged": [], "proposed": [], "conflicts": 0}


def test_two_speakers_passing_for_one_person_are_both_proposals():  # safeguard 4
    state = _state(H2={}, H5={})
    matches = [
        {"speaker_id": "H2", "candidates": [_cand("p-1", 3, 0.9)]},
        {"speaker_id": "H5", "candidates": [_cand("p-1", 2, 0.88)]},
    ]
    out = v.tag_voices(state, matches, {}, CFG)
    assert out["tagged"] == []
    assert {p["reason"] for p in out["proposed"]} == {"not_one_to_one"}


def test_a_person_already_bound_in_the_hour_is_not_tagged_again():  # safeguard 4
    state = _state(H1={"name": "Dana Reyes", "name_source": "own_turn"}, H2={})
    state["voice"]["tags"]["H1"] = {"entity_id": "p-1", "name": "Dana Reyes", "via": "card"}
    out = v.tag_voices(
        state, [{"speaker_id": "H2", "candidates": [_cand("p-1", 3, 0.95)]}], {}, CFG
    )
    assert out["proposed"][0]["reason"] == "person_already_in_hour"


def test_the_hours_own_card_wins_over_a_voice_match():  # safeguard 5
    state = _state(H2={"name": "Lee Park", "name_source": "own_turn"})
    people = {"lee park": {"entity_id": "p-7"}}
    out = v.tag_voices(state, [{"speaker_id": "H2", "candidates": [_cand("p-1", 3, 0.95)]}],
                       people, CFG)  # fmt: skip
    assert out["conflicts"] == 1 and out["proposed"][0]["reason"] == "card_conflict"
    assert "H2" not in state["voice"]["tags"]


def test_a_card_that_names_a_voice_tagged_speaker_someone_else_re_tags_it():
    state = _state(H2={"name": "Lee Park", "name_source": "own_turn"})
    state["voice"]["tags"]["H2"] = {"entity_id": "p-1", "name": "Dana Reyes",
                                    "via": "voice_match", "score": 0.9}  # fmt: skip
    out = v.bind_cards(state, {"lee park": {"entity_id": "p-7"}})
    assert out["bound"] == ["H2"] and out["conflicts"] == 1
    assert state["voice"]["tags"]["H2"] == {"entity_id": "p-7", "name": "Lee Park", "via": "card"}
    assert state["voice"]["proposals"][0]["reason"] == "card_conflict"


def test_a_card_for_a_person_another_speaker_holds_by_voice_revokes_that_tag():
    # Run N: H2 is tagged by voice as Dana (p-1).
    state = _state(H2={"role": "guest"}, H5={})
    v.tag_voices(state, [{"speaker_id": "H2", "candidates": [_cand("p-1", 3, 0.9)]}], {}, CFG)
    assert state["speakers"]["H2"]["name_source"] == "voice_match"
    # Run N+1: H5's own lower third names Dana.
    state["speakers"]["H5"] = {"name": "Dana Reyes", "name_source": "own_turn"}
    out = v.bind_cards(state, {"dana reyes": {"entity_id": "p-1"}})
    assert out["bound"] == ["H5"] and out["revoked"] == ["H2"] and out["conflicts"] == 1
    assert state["voice"]["tags"] == {
        "H5": {"entity_id": "p-1", "name": "Dana Reyes", "via": "card"}
    }
    assert state["speakers"]["H2"] == {"role": "guest"}
    assert state["voice"]["proposals"][-1]["speaker"] == "H2"
    assert state["voice"]["proposals"][-1]["reason"] == "card_conflict"
    assert state["voice"]["conflicts"] == 1
    # A voice match of H2 for Dana now is a proposal, not a second tag.
    again = v.tag_voices(
        state, [{"speaker_id": "H2", "candidates": [_cand("p-1", 3, 0.95)]}], {}, CFG
    )
    assert again["tagged"] == [] and again["proposed"][0]["reason"] == "person_already_in_hour"


def test_a_card_bound_speaker_is_not_rebound_every_run():
    state = _state(H2={"name": "Lee Park", "name_source": "own_turn"})
    v.bind_cards(state, {"lee park": {"entity_id": "p-7"}})
    # A later tail that does not name Lee leaves the bound speaker alone.
    assert v.bind_cards(state, {}) == {"bound": [], "unresolved": [], "conflicts": 0,
                                       "revoked": []}  # fmt: skip


def test_an_unresolved_card_name_is_reported_not_bound():
    state = _state(H2={"name": "Lee Park", "name_source": "own_turn"})
    assert v.bind_cards(state, {})["unresolved"] == [{"speaker_id": "H2", "name": "Lee Park"}]


# ---------------------------------------------------------------------------- storing


def _cands(speaker: str, *retained: float) -> dict:
    return {
        speaker: [
            {"key": "-", "sentence_id": f"s{i}", "start_ms": i * 5000, "end_ms": i * 5000 + 4000,
             "retained_sec": sec, "vector": [0.1] * 256}
            for i, sec in enumerate(retained)
        ]
    }  # fmt: skip


def test_only_card_bound_speakers_are_stored_up_to_three_long_voiceprints():
    state = _state(H1={}, H2={})
    state["voice"]["tags"]["H1"] = {"entity_id": "p-1", "via": "card"}
    state["voice"]["tags"]["H2"] = {"entity_id": "p-2", "via": "voice_match"}
    candidates = {**_cands("H1", 1.5, 3.0, 4.0, 2.5, 6.0), **_cands("H2", 5.0, 5.0, 5.0)}
    vectors, attaches = v.select_store(state, candidates, CFG, tenant_id="t-1")
    assert [a["speaker"] for a in attaches] == ["H1"]
    keys = attaches[0]["keys"]
    assert keys == [f"{HOUR}#seg:20000-24000#opt:speaker", f"{HOUR}#seg:10000-14000#opt:speaker",
                    f"{HOUR}#seg:5000-9000#opt:speaker"]  # fmt: skip
    assert state["voice"]["stored"]["H1"] == keys
    assert (
        vectors[0]["metadata"]["speaker_id"] == "H1"
        and vectors[0]["metadata"]["tenant_id"] == "t-1"
    )
    assert attaches[0]["evidence"][0] == {
        "entityRef": {"entityId": "p-1"},
        "vectorIndexId": "vidx-audio-speaker-segment",
        "vectorKey": keys[0],
        "sourceAssetId": HOUR,
    }
    # Already stored: nothing again.
    assert v.select_store(state, candidates, CFG, tenant_id="t-1") == ([], [])


def test_ack_discards_the_keys_of_an_attach_that_will_never_apply():
    state = _state(H1={})
    state["voice"]["stored"] = {"H1": ["k1", "k2"], "H3": ["k9"]}
    attach = {"id": "a4", "kind": "attach_voice_evidence", "speaker": "H1", "keys": ["k1", "k2"]}
    queued = v.acknowledge_voice(state, [], [attach], finalized=False)
    assert queued == ["k1", "k2"] and "H1" not in state["voice"]["stored"]
    # At finalize every stored speaker never attached goes too.
    queued = v.acknowledge_voice(state, [], [], finalized=True)
    assert queued == ["k9"] and state["voice"]["discard"] == ["k1", "k2", "k9"]


def test_a_409_dead_attach_raises_a_pointer_held_proposal_and_a_conflict():
    state = _state(H1={})
    state["voice"]["tags"]["H1"] = {"entity_id": "p-1", "name": "Dana Reyes", "via": "card"}
    state["voice"]["stored"] = {"H1": ["k1"]}
    attach = {"id": "a4", "kind": "attach_voice_evidence", "speaker": "H1", "entity_id": "p-1",
              "keys": ["k1"], "last_error": "409 EVIDENCE_POINTER_HELD"}  # fmt: skip
    queued = v.acknowledge_voice(state, [], [attach], finalized=False)
    assert queued == ["k1"]
    assert state["voice"]["proposals"] == [
        {"speaker": "H1", "entity_id": "p-1", "name": "Dana Reyes", "score": None,
         "votes": None, "reason": "pointer_held"}
    ]  # fmt: skip
    assert state["voice"]["conflicts"] == 1
    # Any other dead attach deletes its keys without a proposal.
    state["voice"]["stored"] = {"H2": ["k2"]}
    other = {**attach, "speaker": "H2", "keys": ["k2"], "last_error": "500 INTERNAL"}
    v.acknowledge_voice(state, [], [other], finalized=False)
    assert len(state["voice"]["proposals"]) == 1 and state["voice"]["conflicts"] == 1


def test_an_applied_attach_is_recorded_and_kept_at_finalize():
    state = _state(H1={})
    state["voice"]["stored"] = {"H1": ["k1"]}
    attach = {"id": "a4", "kind": "attach_voice_evidence", "speaker": "H1", "entity_id": "p-1"}
    v.acknowledge_voice(state, [attach], [], finalized=True)
    assert state["voice"]["attached"] == {"H1": "p-1"} and state["voice"]["discard"] == []


# ---------------------------------------------------------------------------- speaker ids


def test_the_prompts_hint_map_is_kept_only_when_one_to_one_in_a_window():
    speakers = {"w01_spk_0": {"locals": ["w01_spk_0"]}, "w01_spk_1": {"locals": ["w01_spk_1"]}}
    accepted, refused = v.accept_hint(
        [
            {"speaker_id": "w02_spk_0", "hour_speaker": "w01_spk_0"},
            {"speaker_id": "w02_spk_1", "hour_speaker": "w01_spk_1"},
            {"speaker_id": "w02_spk_2", "hour_speaker": "w01_spk_1"},
            {"speaker_id": "w02_spk_3", "hour_speaker": "nobody"},
        ],
        speakers,
    )
    assert accepted == {"w02_spk_0": "w01_spk_0"}
    assert {(x["speaker_id"], x["reason"]) for x in refused} == {
        ("w02_spk_1", "not_one_to_one"), ("w02_spk_2", "not_one_to_one"),
        ("w02_spk_3", "unknown"),
    }  # fmt: skip


def test_merges_fold_speakers_segments_and_voice():
    state = _state(H1={"name": "Dana", "first_ms": 0, "last_ms": 9, "locals": ["w01_spk_0"]},
                   H4={"first_ms": 5, "last_ms": 99, "locals": ["w03_spk_1"]})  # fmt: skip
    state["segments"] = [{"participants": [{"speaker_id": "H4"}], "on_screen_speakers": ["H4"]}]
    state["voice"]["stored"] = {"H4": ["k1"]}
    v.apply_merges(state, [{"from": "H4", "into": "H1"}])
    assert state["speakers"] == {"H1": {"name": "Dana", "first_ms": 0, "last_ms": 99,
                                        "locals": ["w01_spk_0", "w03_spk_1"]}}  # fmt: skip
    assert state["segments"][0]["participants"][0]["speaker_id"] == "H1"
    assert state["segments"][0]["on_screen_speakers"] == ["H1"]
    assert state["voice"]["stored"] == {"H1": ["k1"]}


def test_a_merge_of_two_differently_carded_speakers_is_dropped():
    state = _state(H1={"name": "Alice Grant", "name_source": "own_turn"},
                   H4={"name": "Bob Stone", "name_source": "own_turn"})  # fmt: skip
    state["segments"] = [{"participants": [{"speaker_id": "H4"}]}]
    refused: list = []
    assert v.apply_merges(state, [{"from": "H4", "into": "H1"}], refused) == {}
    assert refused == [{"from": "H4", "into": "H1", "reason": "names_differ"}]
    assert set(state["speakers"]) == {"H1", "H4"}
    assert state["segments"][0]["participants"][0]["speaker_id"] == "H4"


# ---------------------------------------------------------------------------- through decide_run


ITEMS = [
    {
        "start_time": "00:00:00.000",
        "end_time": "00:02:00.000",
        "kind": "interview",
        "subject": "Rates",
        "boundary_reason": "A turn to rates",
        "participants": [
            {"speaker_id": "H1", "name": "Dana Reyes", "name_on_screen_origin": "own_turn"},
            {"speaker_id": "H2"},
        ],
        "open": True,
    }
]


def _hour() -> dict:
    return {
        "schema": "live-hour/1",
        "hour_asset_id": HOUR,
        "source_asset_id": "source-1",
        "status": "open",
        "segments": [],
        "next_seq": 1,
        "settled_until_ms": 0,
        "processed_until_ms": 0,
        "outbox": {"seq": 0, "pending": [], "failed": []},
        "speakers": {},
    }


def test_shadow_with_the_switch_persistent_binds_stores_and_tags():
    voice_input = {
        "speaker_map": {"w01_spk_0": "H1", "w01_spk_1": "H2"},
        "candidates": _cands("H1", 3.0, 3.0, 3.0),
        "matches": [{"speaker_id": "H2", "candidates": [_cand("p-9", 3, 0.91, "Lee Park")]}],
        "people": {"dana reyes": {"entity_id": "p-1"}},
        "tenant_id": "t-1",
    }
    mid = r.decide_run(
        copy.deepcopy(_hour()), ITEMS, head_ms=60_000, finalize=False, mode="shadow",
        policy_overrides={"speakers": "voiceprint", "voice_persistence": "persistent"},
        voice_input=voice_input,
    )  # fmt: skip
    # Mid-hour the card binds and the voice tags, but nothing is stored yet.
    assert mid.hour["voice"]["tags"]["H1"]["via"] == "card"
    assert mid.actions == [] and mid.vectors == [] and mid.hour["voice"]["stored"] == {}
    result = r.decide_run(
        copy.deepcopy(_hour()), ITEMS, head_ms=120_000, finalize=True, mode="shadow",
        policy_overrides={"speakers": "voiceprint", "voice_persistence": "persistent"},
        voice_input=voice_input,
    )  # fmt: skip
    hour = result.hour
    assert hour["voice"]["tags"]["H1"]["via"] == "card"
    assert hour["voice"]["tags"]["H2"]["via"] == "voice_match"
    assert hour["speakers"]["H1"]["locals"] == ["w01_spk_0"]
    assert [a["kind"] for a in result.actions] == ["attach_voice_evidence"]
    assert len(result.vectors) == 3 and result.voice["stored"] == ["H1"]
    assert hour["policy"]["speakers"] == "voiceprint"


def test_at_finalize_a_card_naming_two_voices_or_gone_stale_stores_nothing():
    state = _state(
        H1={"name": "Kim Ghattas", "name_source": "own_turn"},
        H2={"name": "Kim Ghattas", "name_source": "own_turn"},
        H3={"name": "Nancy Clark", "name_source": "transcript"},
        H4={"name": "Lee Park", "name_source": "own_turn"},
    )
    for speaker, person, name in (
        ("H1", "p-k", "Kim Ghattas"),
        ("H2", "p-k", "Kim Ghattas"),
        ("H3", "p-k2", "Kim Ghattas"),
        ("H4", "p-l", "Lee Park"),
    ):
        state["voice"]["tags"][speaker] = {"entity_id": person, "name": name, "via": "card"}
    out = v.unbind_unsafe_cards(state)
    assert sorted((u["speaker"], u["reason"]) for u in out["unbound"]) == [
        ("H1", "card_not_one_to_one"),
        ("H2", "card_not_one_to_one"),
        ("H3", "stale"),
    ]
    assert list(state["voice"]["tags"]) == ["H4"] and out["conflicts"] == 2
    assert {p["speaker"] for p in state["voice"]["proposals"]} == {"H1", "H2"}
    candidates = {
        **_cands("H1", 3.0),
        **_cands("H2", 3.0),
        **_cands("H3", 3.0),
        **_cands("H4", 3.0),
    }
    _, attaches = v.select_store(state, candidates, CFG, tenant_id="t-1")
    assert [a["speaker"] for a in attaches] == ["H4"]  # fmt: skip


def test_without_the_switch_persistent_nothing_is_tagged_or_stored():
    result = r.decide_run(
        copy.deepcopy(_hour()), ITEMS, head_ms=120_000, finalize=False, mode="shadow",
        policy_overrides={"speakers": "voiceprint", "voice_persistence": "hour_only"},
        voice_input={"speaker_map": {"w01_spk_0": "H1"}, "people": {"dana reyes": {"entity_id": "p"}}},
    )  # fmt: skip
    assert result.actions == [] and result.vectors == []
    assert result.hour.get("voice", {}).get("tags", {}) == {}


def test_model_hint_applies_the_prompts_map_to_the_participants():
    hour = _hour()
    hour["speakers"] = {"w01_spk_0": {"name": "Dana Reyes", "locals": ["w01_spk_0"]}}
    items = [
        {**ITEMS[0], "participants": [{"speaker_id": "w02_spk_1"}, {"speaker_id": "w02_spk_0"}]}
    ]
    result = r.decide_run(
        hour, items, head_ms=120_000, finalize=False, mode="shadow",
        policy_overrides={"speakers": "model_hint", "voice_persistence": "off"},
        voice_input={"partition_speaker_map": [{"speaker_id": "w02_spk_1", "hour_speaker": "w01_spk_0"}]},
    )  # fmt: skip
    ids = [p["speaker_id"] for p in result.hour["segments"][0]["participants"]]
    assert ids == ["w01_spk_0", "w02_spk_0"]
    assert result.hour["speakers"]["w01_spk_0"]["locals"] == ["w01_spk_0", "w02_spk_1"]
    assert result.voice["hint_accepted"] == {"w02_spk_1": "w01_spk_0"}


def test_acknowledge_queues_a_dead_attach_for_deletion():
    hour = _hour()
    hour["voice"] = {**v.blank_voice(), "stored": {"H1": ["k1"]}}
    hour["outbox"] = {"seq": 1, "pending": [{"id": "a1", "kind": "attach_voice_evidence",
                                             "speaker": "H1", "keys": ["k1"], "attempts": 2}],
                      "failed": []}  # fmt: skip
    state, dead, _ = r.acknowledge(hour, [], [{"id": "a1", "status": 400, "code": "OFF"}], now="t")
    assert [a["id"] for a in dead] == ["a1"]
    assert state["voice"]["discard"] == ["k1"] and state["voice"]["stored"] == {}


def test_acknowledge_raises_a_conflict_for_a_409_attach():
    hour = _hour()
    hour["voice"] = {**v.blank_voice(), "stored": {"H1": ["k1"]}}
    hour["outbox"] = {"seq": 1, "pending": [{"id": "a1", "kind": "attach_voice_evidence",
                                             "speaker": "H1", "entity_id": "p-1", "keys": ["k1"],
                                             "attempts": 2}],
                      "failed": []}  # fmt: skip
    failed = [{"id": "a1", "status": 409, "code": "EVIDENCE_POINTER_HELD"}]
    state, _, _ = r.acknowledge(hour, [], failed, now="t")
    assert state["voice"]["conflicts"] == 1
    assert state["voice"]["proposals"][0]["reason"] == "pointer_held"
    assert state["voice"]["discard"] == ["k1"]
