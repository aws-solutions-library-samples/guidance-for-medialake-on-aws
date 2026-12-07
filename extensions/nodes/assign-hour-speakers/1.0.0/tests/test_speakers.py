"""assign-hour-speakers' pure rules: modes, utterances, assignment, merges, votes."""

from __future__ import annotations

import pytest
import speakers as sp


def _vec(*head: float) -> list[float]:
    """A 256-d vector whose first components are ``head`` (the rest zero)."""
    return [*head, *([0.0] * (256 - len(head)))]


def _row(local: str, start_ms: int, vector: list[float], retained: float = 3.0) -> dict:
    return {
        "id": f"u{start_ms}_{local}",
        "speaker_id": local,
        "start_ms": start_ms,
        "end_ms": start_ms + 4000,
        "embedding": vector,
        "retained_sec": retained,
        "quality": "high",
    }


A, B, C = _vec(1.0, 0.0, 0.0), _vec(0.0, 1.0, 0.0), _vec(0.0, 0.0, 1.0)


@pytest.mark.parametrize(
    ("configured", "switch", "mode"),
    [
        ("auto", "off", "model_hint"),
        ("auto", "hour_only", "voiceprint"),
        ("auto", "persistent", "voiceprint"),
        ("voiceprint", "off", "model_hint"),
        ("window", "persistent", "window"),
        ("model_hint", "persistent", "model_hint"),
        ("auto", "nonsense", "model_hint"),
    ],
)
def test_the_mode_follows_the_switch_and_never_exceeds_it(configured, switch, mode):
    assert sp.speaker_mode(configured, switch) == mode


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        sp.speaker_mode("guess", "off")


def test_new_utterances_are_the_new_stretch_timed_from_its_start():
    cues = [
        {"start_time": "00:00:10.000", "end_time": "00:00:14.000", "speaker_id": "w01_spk_0"},
        {"start_time": "00:01:00.000", "end_time": "00:01:05.500", "speaker_id": "w02_spk_1"},
        {"start_time": "00:01:06.000", "end_time": "00:01:06.000", "speaker_id": "w02_spk_1"},
    ]
    rows = sp.new_utterances(cues, 60_000)
    assert rows == [
        {
            "speaker_id": "w02_spk_1",
            "start_ms": 60_000,
            "end_ms": 65_500,
            "id": "u60000_w02_spk_1",
            "start": 0.0,
            "end": 5.5,
        }
    ]


def test_new_utterances_keep_the_longest_under_the_cap_in_time_order():
    cues = [
        {"start_time": f"00:00:{s:02d}.000", "end_time": f"00:00:{s + d:02d}.000",
         "speaker_id": "w01_spk_0"}
        for s, d in ((0, 1), (10, 5), (20, 3))
    ]  # fmt: skip
    assert [r["start_ms"] for r in sp.new_utterances(cues, 0, limit=2)] == [10_000, 20_000]


def test_a_new_window_speaker_with_a_matching_voice_takes_the_hour_speaker():
    first = sp.assign(None, [_row("w01_spk_0", 0, A), _row("w01_spk_1", 5000, B)],
                      ["w01_spk_0", "w01_spk_1"])  # fmt: skip
    assert first.speaker_map == {"w01_spk_0": "H1", "w01_spk_1": "H2"}
    second = sp.assign(first.state, [_row("w02_spk_0", 60_000, B), _row("w02_spk_1", 65_000, C)],
                       ["w01_spk_0", "w01_spk_1", "w02_spk_0", "w02_spk_1"])  # fmt: skip
    assert second.speaker_map["w02_spk_0"] == "H2"
    assert second.speaker_map["w02_spk_1"] == "H3"
    assert second.new_speakers == ["H3"]


def test_two_speakers_of_one_window_are_never_one_hour_speaker():
    first = sp.assign(None, [_row("w01_spk_0", 0, A)], ["w01_spk_0"])
    second = sp.assign(
        first.state,
        [_row("w02_spk_0", 60_000, A), _row("w02_spk_1", 61_000, _vec(0.99, 0.1, 0.0))],
        ["w02_spk_0", "w02_spk_1"],
    )
    assert second.speaker_map["w02_spk_0"] == "H1"
    assert second.speaker_map["w02_spk_1"] == "H2"


def test_a_speaker_with_no_voiceprint_gets_an_hour_id_of_its_own():
    result = sp.assign(None, [], ["w01_spk_0"])
    assert result.speaker_map == {"w01_spk_0": "H1"} and result.unvoiced == ["w01_spk_0"]


def test_converged_hour_speakers_that_never_shared_a_window_merge():
    state = sp.assign(None, [_row("w01_spk_0", 0, A)], ["w01_spk_0"]).state
    # w02's speaker is not similar enough at first sight (0.6) ...
    state = sp.assign(state, [_row("w02_spk_0", 60_000, _vec(0.5, 0.86, 0.0))],
                      ["w02_spk_0"], similarity=0.9).state  # fmt: skip
    assert sp.resolve(state, "w02_spk_0") == "H2"
    # ... and a merge threshold it passes merges it into H1.
    merged = sp.assign(state, [], [], merge_similarity=0.4)
    assert merged.merges == [{"from": "H2", "into": "H1", "score": pytest.approx(0.5, abs=0.01)}]
    assert merged.speaker_map["w02_spk_0"] == "H1"


def _converged_pair() -> dict:
    """H1 (w01) and H2 (w02): two hour speakers whose voices pass a 0.4 merge threshold."""
    state = sp.assign(None, [_row("w01_spk_0", 0, A)], ["w01_spk_0"]).state
    return sp.assign(state, [_row("w02_spk_0", 60_000, _vec(0.5, 0.86, 0.0))],
                     ["w02_spk_0"], similarity=0.9).state  # fmt: skip


@pytest.mark.parametrize(
    ("hour", "reason"),
    [
        (
            {"speakers": {"H1": {"name": "Alice Grant", "name_source": "own_turn"},
                          "H2": {"name": "Bob Stone", "name_source": "confirmed"}}},
            "names_differ",
        ),
        (
            {"speakers": {"H1": {}, "H2": {}},
             "voice": {"tags": {"H1": {"entity_id": "p-1", "via": "card"},
                                "H2": {"entity_id": "p-2", "via": "voice_match"}}}},
            "people_differ",
        ),
    ],
)  # fmt: skip
def test_speakers_the_hour_knows_as_two_people_are_never_merged_by_voice(hour, reason):
    result = sp.assign(_converged_pair(), [], [], merge_similarity=0.4,
                       identities=sp.identities(hour))  # fmt: skip
    assert result.merges == []
    assert result.refused_merges == [
        {"a": "H1", "b": "H2", "score": pytest.approx(0.5, abs=0.01), "reason": reason}
    ]
    assert result.speaker_map == {"w01_spk_0": "H1", "w02_spk_0": "H2"}
    assert "H2" not in result.state["merged"]


def test_one_named_speaker_and_one_unnamed_still_merge():
    hour = {"speakers": {"H1": {"name": "Alice Grant", "name_source": "own_turn"},
                         "H2": {"name": "Alice", "name_source": "transcript"}}}  # fmt: skip
    result = sp.assign(_converged_pair(), [], [], merge_similarity=0.4,
                       identities=sp.identities(hour))  # fmt: skip
    assert [m["from"] for m in result.merges] == ["H2"] and result.refused_merges == []


def test_speakers_that_shared_a_window_never_merge():
    state = sp.assign(None, [_row("w01_spk_0", 0, A), _row("w01_spk_1", 1000, A)],
                      ["w01_spk_0", "w01_spk_1"], similarity=0.99).state  # fmt: skip
    assert sp.assign(state, [], [], merge_similarity=0.1).merges == []


def test_best_voiceprints_keep_the_three_longest_clean_ones():
    rows = [
        _row("w01_spk_0", i * 5000, A, retained=r) for i, r in enumerate((1.0, 2.5, 4.0, 3.0, 5.0))
    ]
    state = sp.assign(None, rows, ["w01_spk_0"]).state
    assert [b["retained_sec"] for b in state["best"]["H1"]] == [5.0, 4.0, 3.0]
    found = sp.candidates(state, "hour-1")["H1"]
    assert found[0]["key"] == "hour-1#seg:20000-24000#opt:speaker"


def test_probes_skip_tagged_speakers_and_speakers_without_three():
    rows = [_row("w01_spk_0", i * 5000, A) for i in range(3)] + [_row("w01_spk_1", 99_000, B)]
    state = sp.assign(None, rows, ["w01_spk_0", "w01_spk_1"]).state
    assert {p["speaker_id"] for p in sp.probes(state, set())} == {"H1"}
    assert sp.probes(state, {"H1"}) == []


def test_votes_count_per_person_and_only_bound_vectors_vote():
    hits = [
        ("H1", [{"key": "k1", "assetId": "old", "score": 0.9},
                {"key": "k2", "assetId": "old", "score": 0.88},
                {"key": "k3", "assetId": "old", "score": 0.95},
                {"key": "own", "assetId": "hour-1", "score": 0.99}]),
        ("H1", [{"key": "k2", "assetId": "old", "score": 0.86},
                {"key": "k4", "assetId": "old", "score": 0.7}]),
    ]  # fmt: skip
    holders = {"k1": "p-1", "k2": "p-1", "k3": "", "k4": "p-2", "own": "p-9"}
    votes = sp.vote(hits, holders, asset_id="hour-1", min_score=0.8)
    assert votes == {"H1": {"p-1": {"entity_id": "p-1", "votes": 2, "scores": [0.9, 0.86]}}}


def test_model_hint_maps_recorded_locals_and_offers_names_and_lines():
    hour_speakers = {"w01_spk_0": {"name": "Dana", "locals": ["w01_spk_0", "w03_spk_1"]}}
    assert sp.hint_map(hour_speakers) == {"w01_spk_0": "w01_spk_0", "w03_spk_1": "w01_spk_0"}
    slot = sp.hint_slot(hour_speakers, [{"speaker_id": "w01_spk_0", "text": "Hello"}])
    assert slot == [{"speaker_id": "w01_spk_0", "hour_speaker": "w01_spk_0", "name": "Dana",
                     "role": None, "affiliation": None, "recent_lines": ["Hello"]}]  # fmt: skip


# ---------------------------------------------------------------- 1.1.0 global speakers


def _resolved_state(*speakers: tuple[str, list[str], int]) -> dict:
    """A state with each ``(H, windows, clean sentences)`` voiced and 2 s per sentence."""
    state = sp.blank_state()
    for speaker, windows, count in speakers:
        state["centroids"][speaker] = A
        state["counts"][speaker] = count
        state["speech_ms"][speaker] = 2000 * count
        state["windows"][speaker] = windows
    return state


def test_a_new_state_carries_an_assignment_id_and_global_fields():
    state = sp.blank_state(first_number=4)
    assert state["schema"] == "hour-speakers/2" and state["next"] == 4
    assert len(state["assignment_id"]) == 16 and state["global"] == {}
    assert sp.blank_state()["assignment_id"] != state["assignment_id"]


def test_a_v1_state_is_read_as_v2():
    old = {"schema": "hour-speakers/1", "next": 3, "centroids": {"H1": A}, "counts": {"H1": 4}}
    new = sp.migrate(old)
    assert new["schema"] == "hour-speakers/2" and new["next"] == 3
    assert new["global"] == {} and new["speech_ms"] == {} and len(new["assignment_id"]) == 16
    assert old["schema"] == "hour-speakers/1"  # not mutated


def test_first_number_is_above_the_hours_highest_h():
    assert sp.first_number({"H2": {}, "H11": {}, "w03_spk_1": {}}) == 12
    assert sp.first_number({}) == 1


def test_assign_accumulates_clean_speech_per_hour_speaker():
    rows = [
        _row("w01_spk_0", 0, A),
        _row("w01_spk_0", 5000, A),
        {**_row("w01_spk_0", 9000, A), "quality": "low"},
    ]
    result = sp.assign(None, rows, ["w01_spk_0"])
    assert result.state["speech_ms"] == {"H1": 8000}


def test_a_reset_state_starts_above_the_hours_ids():
    result = sp.assign(None, [_row("w01_spk_0", 0, A)], ["w01_spk_0"], first_number=6)
    assert result.speaker_map == {"w01_spk_0": "H6"}


def test_resolve_request_sends_every_speaker_and_resolves_those_with_enough_speech():
    state = _resolved_state(("H1", ["w01", "w02"], 3), ("H2", ["w02"], 2))
    should, request = sp.resolve_request(state, {"speakers": {}})
    assert should is True
    by = {s["hourSpeakerId"]: s for s in request["speakers"]}
    assert by["H1"]["resolve"] is True and by["H1"]["windows"] == [1, 2]
    assert by["H1"]["speechSeconds"] == 6.0 and len(by["H1"]["centroid"]) == 256
    assert by["H2"] == {"hourSpeakerId": "H2", "windows": [2], "resolve": False}


def test_nothing_new_is_no_call():
    state = _resolved_state(("H1", ["w01"], 3))
    state["global"]["H1"] = {"globalSpeakerId": "vs_1", "resolvedSentences": 3, "coocSent": []}
    should, _request = sp.resolve_request(state, {})
    assert should is False


def test_a_grown_speaker_is_sent_again():
    state = _resolved_state(("H1", ["w01"], 6))
    state["global"]["H1"] = {"globalSpeakerId": "vs_1", "resolvedSentences": 3, "coocSent": []}
    should, request = sp.resolve_request(state, {})
    assert should is True and request["speakers"][0]["resolve"] is True


def test_two_resolved_speakers_newly_sharing_a_window_trigger_a_call():
    state = _resolved_state(("H1", ["w01", "w02"], 3), ("H2", ["w02"], 3))
    for speaker in ("H1", "H2"):
        state["global"][speaker] = {"globalSpeakerId": "vs_" + speaker[1:], "resolvedSentences": 3,
                                    "coocSent": []}  # fmt: skip
    should, request = sp.resolve_request(state, {})
    assert should is True
    assert not any(s["resolve"] for s in request["speakers"])
    sp.apply_resolve(state, request, {"speakers": []})
    assert state["global"]["H1"]["coocSent"] == ["H2"]
    assert sp.resolve_request(state, {})[0] is False


def test_only_name_evidence_is_sent_as_identity():
    hour = {
        "speakers": {
            "H1": {"name": "Dana Reyes", "name_source": "own_turn", "entity_id": "p-1"},
            "H2": {"name": "Sam", "name_source": "transcript"},
        },
        "voice": {"tags": {"H2": {"entity_id": "p-9", "via": "voice_match"}}},
    }
    assert sp.resolve_identity(hour, "H1") == {
        "name": "Dana Reyes",
        "nameSource": "own_turn",
        "personId": "p-1",
    }
    assert sp.resolve_identity(hour, "H2") is None


def test_apply_resolve_keeps_deferred_speakers_and_follows_cluster_merges():
    state = _resolved_state(("H1", ["w01"], 3), ("H2", ["w03"], 4))
    request = sp.resolve_request(state, {})[1]
    sp.apply_resolve(
        state,
        request,
        {
            "speakers": [
                {"hourSpeakerId": "H1", "status": "minted", "globalSpeakerId": "vs_9", "number": 9},
                {"hourSpeakerId": "H2", "status": "deferred", "reason": "mint_budget"},
            ],
            "merged": [{"from": "vs_9", "into": "vs_2"}],
        },
    )
    assert set(state["global"]) == {"H1"}
    assert state["global"]["H1"]["globalSpeakerId"] == "vs_2"
    assert sp.global_speakers(state) == {
        "H1": {"globalSpeakerId": "vs_2", "number": 9, "personId": None}
    }


def test_an_in_hour_merge_of_a_resolved_speaker_is_sent():
    state = _resolved_state(("H1", ["w01"], 3), ("H2", ["w03"], 3))
    state["global"]["H2"] = {"globalSpeakerId": "vs_2", "resolvedSentences": 3, "coocSent": []}
    state["global"]["H1"] = {"globalSpeakerId": "vs_1", "resolvedSentences": 3, "coocSent": []}
    sp._merge_converged(state, 0.75, 2.0, {})
    assert state["pending_merges"] == [{"from": "H2", "into": "H1"}]
    should, request = sp.resolve_request(state, {})
    assert should is True and request["merges"] == [{"from": "H2", "into": "H1"}]
    assert {s["hourSpeakerId"] for s in request["speakers"]} == {"H1", "H2"}
