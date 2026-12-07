"""summarize-live-interview's pure helpers: cues, slots, the answer checks, the rewrite."""

from __future__ import annotations

import json
from typing import Any

import pytest
import summary as s

NO_CHANGE = object()

#: An interview from 00:10:00 to 00:20:00 with an ad break 00:14:00-00:16:00 cut out.
REQUEST: dict[str, Any] = {
    "subject": "The budget",
    "boundaryReason": "Turn to the budget",
    "startMs": 600_000,
    "endMs": 1_200_000,
    "parts": [{"startMs": 600_000, "endMs": 840_000}, {"startMs": 960_000, "endMs": 1_200_000}],
    "breaks": [{"startMs": 840_000, "endMs": 960_000}],
    "participants": [
        {
            "speakerId": "H_1",
            "name": "Sam Host",
            "role": "presenter",
            "affiliation": "Example News",
            "personId": "entity-host",
        },
        {
            "speakerId": "H_2",
            "name": "Jane Doe",
            "role": "finance minister",
            "affiliation": None,
            "personId": "entity-jane",
        },
        {"speakerId": "H_3", "name": None, "role": None, "affiliation": None, "personId": ""},
    ],
    "speakers": {
        "H_1": {"name": "Sam Host", "role": "presenter", "affiliation": "Example News"},
        "H_2": {"name": "Jane Doe", "role": "finance minister"},
    },
    "organizations": ["Example News"],
    "topics": [{"category": "Politics", "description": "the budget"}],
    "locations": ["the capital"],
    "mentionedPeople": [],
}


def _cue(start: str, end: str, speaker: str, text: str) -> dict[str, Any]:
    return {"id": 0, "start_time": start, "end_time": end, "speaker_id": speaker, "text": text}


TRANSCRIPT = json.dumps(
    [
        _cue("00:09:00.000", "00:09:59.000", "H_1", "Before the interview."),
        _cue("00:10:00.000", "00:10:30.000", "H_1", "Welcome, minister."),
        _cue("00:10:30.000", "00:13:59.000", "H_2", "The deficit will halve by 2027."),
        _cue("00:14:30.000", "00:15:00.000", "H_4", "Buy our soap."),
        _cue("00:16:00.000", "00:17:00.000", "H_3", "A question from the floor."),
        _cue("00:17:00.000", "00:19:59.000", "H_2", "Pay rises of 3 percent are affordable."),
        _cue("00:20:00.000", "00:21:00.000", "H_1", "Now the weather."),
    ]
)

DESCRIPTION = (
    "Jane Doe, the finance minister, defended the new budget's spending cuts, saying the "
    "deficit would halve by 2027 without raising income tax. She argued that public sector "
    "pay rises of 3 percent were affordable because borrowing costs had fallen. She also "
    "announced a review of energy subsidies to report in March."
)


def _answer(**overrides: Any) -> dict[str, Any]:
    return {
        "description": DESCRIPTION,
        "participants": [
            {
                "speaker_id": "H_1",
                "name": "Sam Host",
                "summary": "Sam Host, presenter at Example News, pressed the finance minister "
                "on the budget's spending cuts.",
            },
            {
                "speaker_id": "H_2",
                "name": "Jane Doe",
                "summary": "Jane Doe, the finance minister, defended the budget's spending cuts "
                "and said the deficit would halve by 2027.",
            },
        ],
        **overrides,
    }


# ---------------------------------------------------------------- cues


def test_the_cues_are_the_interview_s_parts_with_the_ad_break_cut_out():
    cues = s.cues_for(REQUEST, TRANSCRIPT, 120_000)
    texts = [c["text"] for c in cues]
    assert texts == [
        "Welcome, minister.",
        "The deficit will halve by 2027.",
        "A question from the floor.",
        "Pay rises of 3 percent are affordable.",
    ]
    assert "Buy our soap." not in texts  # inside the break
    assert set(cues[0]) == {"start_time", "speaker", "text"}
    assert cues[0]["start_time"] == "00:10:00.000"


def test_speakers_are_labelled_by_name_role_and_affiliation_or_as_unidentified():
    cues = s.cues_for(REQUEST, TRANSCRIPT, 120_000)
    assert cues[0]["speaker"] == "Sam Host (presenter, Example News)"
    assert cues[1]["speaker"] == "Jane Doe (finance minister)"
    assert cues[2]["speaker"] == "Unidentified speaker H_3"


def test_a_speaker_known_only_as_a_participant_is_still_named():
    request = {**REQUEST, "speakers": {}}
    assert s.speaker_label(request, "H_2") == "Jane Doe (finance minister)"


def test_an_interview_without_parts_uses_its_whole_span():
    request = {**REQUEST, "parts": [], "breaks": []}
    texts = [c["text"] for c in s.cues_for(request, TRANSCRIPT, 120_000)]
    assert "Buy our soap." in texts and "Before the interview." not in texts


def test_no_transcript_or_no_overlap_gives_no_cues():
    assert s.cues_for(REQUEST, None, 120_000) == []
    assert s.cues_for(REQUEST, "", 120_000) == []
    assert s.cues_for(REQUEST, "not json", 120_000) == []
    late = {**REQUEST, "parts": [{"startMs": 3_000_000, "endMs": 3_100_000}]}
    assert s.cues_for(late, TRANSCRIPT, 120_000) == []


def test_a_long_transcript_keeps_its_opening_and_close_and_marks_the_cut():
    rows = [
        _cue(
            s.fmt_hms(600_000 + i * 1000),
            s.fmt_hms(600_000 + i * 1000 + 900),
            "H_2",
            f"line {i} " * 20,
        )
        for i in range(400)
    ]
    cues = s.cues_for({**REQUEST, "parts": []}, json.dumps(rows), 5_000)
    assert len(json.dumps(cues)) <= 5_000
    markers = [c for c in cues if c["speaker"] == "(transcript trimmed)"]
    assert len(markers) == 1
    assert cues[0]["text"].startswith("line 0 ")
    assert cues[-1]["text"].startswith("line 399 ")
    omitted = int(markers[0]["text"].split()[0])
    assert omitted == 400 - (len(cues) - 1)


# ---------------------------------------------------------------- slots


def test_the_slots_are_strings_and_carry_what_the_partition_found():
    cues = s.cues_for(REQUEST, TRANSCRIPT, 120_000)
    slots = s.slots_for(REQUEST, cues)
    assert set(slots) == {
        "transcript",
        "participants",
        "organizations",
        "topics",
        "locations",
        "subject",
        "start_time",
        "end_time",
    }
    assert all(isinstance(v, str) for v in slots.values())
    assert json.loads(slots["transcript"]) == cues
    assert json.loads(slots["participants"])[1] == {
        "speaker_id": "H_2",
        "name": "Jane Doe",
        "role": "finance minister",
        "affiliation": None,
    }
    assert json.loads(slots["organizations"]) == ["Example News"]
    assert json.loads(slots["locations"]) == ["the capital"]
    assert slots["subject"] == "The budget"
    assert (slots["start_time"], slots["end_time"]) == ("00:10:00.000", "00:20:00.000")


# ---------------------------------------------------------------- the checks


def test_a_substantive_answer_is_accepted():
    assert s.rejection_reasons(_answer(), REQUEST) == []
    assert s.rejection_reasons(json.loads(json.dumps(_answer())), REQUEST) == []


def test_titles_and_initials_do_not_end_a_sentence():
    text = "Dr. Jane Doe of the U.S. Treasury said rates would fall. She gave no date."
    assert s.sentence_count(text) == 2


def _long(sentences: int) -> str:
    return " ".join(
        f"Jane Doe said the budget cuts in sector number {i} would save a great deal of money."
        for i in range(sentences)
    )


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("not an object", "not_a_json_object"),
        ({"description": "N/A", "participants": []}, "description_too_short"),
        ({"description": "N/A", "participants": []}, "placeholder"),
        ({"participants": []}, "description_missing"),
        ({**_answer(), "extra": 1}, "unexpected_keys"),
        (_answer(description="x" * 1300), "description_too_long"),
        (_answer(description=_long(1)), "too_few_sentences"),
        (_answer(description=_long(5)), "too_many_sentences"),
        (_answer(description=DESCRIPTION + " TODO."), "placeholder"),
        (_answer(description=DESCRIPTION.replace("Jane Doe", "[Guest name]")), "placeholder"),
        (_answer(description=DESCRIPTION + " Lorem ipsum."), "placeholder"),
        (_answer(description="No summary. " + DESCRIPTION), "placeholder"),
        (_answer(participants="none"), "participants_invalid"),
        (_answer(participants=_answer()["participants"] * 6), "too_many_participants"),
        (
            _answer(participants=[{"speaker_id": "H_2", "name": "Jane Doe", "summary": ""}]),
            "participant_summary_invalid",
        ),
        (
            _answer(participants=[{"speaker_id": "", "name": "J", "summary": "x" * 80}]),
            "participant_invalid",
        ),
        (_answer(participants=_answer()["participants"][:1]), "participant_missing_summary"),
        (_answer(participants=[]), "participant_missing_summary"),
    ],
)
def test_each_rejection_reason_is_named(answer, reason):
    assert reason in s.rejection_reasons(answer, REQUEST)


def test_a_description_that_only_restates_the_subject_is_rejected():
    request = {**REQUEST, "subject": DESCRIPTION + " More words of the subject label."}
    assert "restates_subject" in s.rejection_reasons(_answer(), request)


def test_an_unnamed_participant_needs_no_summary():
    request = {**REQUEST, "participants": REQUEST["participants"][2:]}
    assert s.rejection_reasons(_answer(participants=[]), request) == []


def test_a_bare_ellipsis_is_a_placeholder():
    assert s._placeholder("...")
    assert s._placeholder(" … ")
    assert not s._placeholder("She said rates would fall... eventually.")


def test_a_fenced_answer_parses():
    assert s.parse_answer("```json\n" + json.dumps(_answer()) + "\n```") == _answer()
    assert s.parse_answer("not json") is None


def test_persons_are_the_request_s_resolved_people_with_their_summaries():
    persons = s.persons_of(_answer(), REQUEST)
    assert [p["personId"] for p in persons] == ["entity-host", "entity-jane"]
    assert persons[1]["name"] == "Jane Doe"
    assert persons[1]["summary"].startswith("Jane Doe, the finance minister")


# ---------------------------------------------------------------- applying a result


def _actions(final: str = "upsert") -> list[dict[str, Any]]:
    metadata = {
        "analysisStatus": "final",
        "description": "Turn to the budget",
        "summaryStatus": "pending",
    }
    first: dict[str, Any]
    if final == "upsert":
        first = {
            "id": "a14",
            "kind": "upsert_interview",
            "seq": 4,
            "entity": {"mintKey": "live-interview:h:4", "metadata": dict(metadata)},
        }
    else:
        first = {
            "id": "a14",
            "kind": "close_interview",
            "seq": 4,
            "entityRef": {"mintKey": "live-interview:h:4"},
            "metadata": dict(metadata),
        }
    return [
        first,
        {"id": "a15", "kind": "set_participants", "seq": 4, "links": []},
        {
            "id": "a16",
            "kind": "upsert_interview",
            "seq": 5,
            "entity": {"mintKey": "live-interview:h:5", "metadata": dict(metadata)},
        },
        {
            "id": "a17",
            "kind": "summarize_interview",
            "seq": 4,
            "entityRef": {"mintKey": "live-interview:h:4"},
            "dependsOn": ["a14"],
            "metadata": dict(metadata),
            "request": REQUEST,
        },
    ]


def _summarized() -> dict[str, Any]:
    return {
        "status": "summarized",
        "reason": None,
        "description": DESCRIPTION,
        "persons": [],
        "contribution": None,
        "attempts": 1,
        "latencyMs": 10,
        "usage": {"inputTokens": 1, "outputTokens": 2},
        "cached": False,
    }


def test_a_summary_is_applied_to_the_same_seq_upsert_and_the_summarize_action():
    before = _actions("upsert")
    out = s.apply_result(before, "a17", _summarized())
    upsert = out[0]["entity"]["metadata"]
    assert upsert["description"] == DESCRIPTION and upsert["summaryStatus"] == "summarized"
    assert out[3]["metadata"]["description"] == DESCRIPTION
    assert out[3]["result"]["status"] == "summarized"
    # Another interview's upsert is left alone, and the input is not mutated.
    assert out[2]["entity"]["metadata"]["description"] == "Turn to the budget"
    assert before[0]["entity"]["metadata"]["summaryStatus"] == "pending"


def test_a_summary_is_applied_to_the_same_seq_close():
    out = s.apply_result(_actions("close"), "a17", _summarized())
    assert out[0]["metadata"]["description"] == DESCRIPTION
    assert out[0]["metadata"]["summaryStatus"] == "summarized"
    assert "summaryReason" not in out[0]["metadata"]


def test_the_summary_contribution_rides_on_the_write_that_holds_it():
    contribution = {"role": "generation", "promptId": "p", "modelId": "m"}
    for final in ("upsert", "close"):
        out = s.apply_result(
            _actions(final), "a17", {**_summarized(), "contribution": contribution}
        )
        assert out[0]["contributions"] == [contribution]
        assert "contributions" not in out[1] and "contributions" not in out[2]
    skipped = s.apply_result(_actions("close"), "a17", s.skipped("model_error"))
    assert "contributions" not in skipped[0]


def test_a_skipped_result_keeps_the_description_and_records_why():
    out = s.apply_result(_actions("upsert"), "a17", s.skipped("summary_rejected"))
    upsert = out[0]["entity"]["metadata"]
    assert upsert["description"] == "Turn to the budget"
    assert (upsert["summaryStatus"], upsert["summaryReason"]) == ("skipped", "summary_rejected")
    assert out[3]["result"]["description"] is None
    assert out[3]["metadata"]["summaryReason"] == "summary_rejected"


def test_an_unknown_action_id_changes_nothing():
    before = _actions()
    assert s.apply_result(before, "a99", _summarized()) == before


# ---------------------------------------------------------------- the cache


def test_the_cache_adds_entries_and_reports_no_change_for_the_same_value():
    first = s.merge_cache(None, {"k": {"status": "summarized"}}, NO_CHANGE)
    assert first == {"schema": s.CACHE_SCHEMA, "entries": {"k": {"status": "summarized"}}}
    assert s.merge_cache(first, {"k": {"status": "summarized"}}, NO_CHANGE) is NO_CHANGE
    second = s.merge_cache(first, {"j": {"status": "summarized"}}, NO_CHANGE)
    assert set(second["entries"]) == {"k", "j"}


# ------------------------------------------------- the story cache, pruned (1.1.1)

MINT = "live-story:01a20d36a663_81782527c0ed:01a20d36a663_81782527c0ed:3"
OTHER = "live-story:01a20d36a663_81782527c0ed:01a20d6db3c5_5e00c4fbe326:1"
DONE = {"status": "summarized", "summary": "A story."}


def test_a_story_keeps_only_its_newest_cached_summary():
    first = s.merge_story_cache(None, {f"{MINT}:1:live": DONE}, NO_CHANGE, now_epoch=1_000)
    second = s.merge_story_cache(first, {f"{MINT}:2:live": DONE}, NO_CHANGE, now_epoch=1_100)
    assert set(second["entries"]) == {f"{MINT}:2:live"}
    assert second["entries"][f"{MINT}:2:live"] == {**DONE, "cachedAt": 1_100}


def test_another_storys_entry_is_left_alone():
    first = s.merge_story_cache(None, {f"{OTHER}:4:live": DONE}, NO_CHANGE, now_epoch=1_000)
    second = s.merge_story_cache(first, {f"{MINT}:1:live": DONE}, NO_CHANGE, now_epoch=1_100)
    assert set(second["entries"]) == {f"{OTHER}:4:live", f"{MINT}:1:live"}


def test_rewriting_the_same_summary_is_no_change_and_keeps_its_time():
    first = s.merge_story_cache(None, {f"{MINT}:1:live": DONE}, NO_CHANGE, now_epoch=1_000)
    assert s.merge_story_cache(first, {f"{MINT}:1:live": DONE}, NO_CHANGE, now_epoch=1_500) is (
        NO_CHANGE
    )


def test_a_final_storys_entry_goes_after_the_idle_timeout():
    keep = s.STORY_CACHE_FINAL_KEEP_SECONDS
    first = s.merge_story_cache(None, {f"{OTHER}:4:final": DONE}, NO_CHANGE, now_epoch=1_000)
    kept = s.merge_story_cache(first, {f"{MINT}:1:live": DONE}, NO_CHANGE, now_epoch=1_000 + keep)
    assert f"{OTHER}:4:final" in kept["entries"]
    gone = s.merge_story_cache(kept, {f"{MINT}:2:live": DONE}, NO_CHANGE, now_epoch=1_001 + keep)
    assert set(gone["entries"]) == {f"{MINT}:2:live"}


def test_a_final_entry_written_by_1_1_0_is_dropped_and_a_live_one_kept():
    legacy = {
        "schema": s.CACHE_SCHEMA,
        "entries": {f"{OTHER}:4:final": DONE, f"{MINT}:1:live": DONE, "interview-key": DONE},
    }
    out = s.merge_story_cache(legacy, {f"{MINT}:2:live": DONE}, NO_CHANGE, now_epoch=5_000)
    assert set(out["entries"]) == {f"{MINT}:2:live", "interview-key"}


# ---------------------------------------------------------------- 1.2.0


def test_the_actions_own_cues_replace_the_transcript():
    action = {"cues": json.loads(TRANSCRIPT)[2:3]}
    cues = s.cues_for(REQUEST, None, 100_000, action)
    assert [c["text"] for c in cues] == ["The deficit will halve by 2027."]
    assert s.cues_for(REQUEST, TRANSCRIPT, 100_000, {"cues": []}) == s.cues_for(
        REQUEST, TRANSCRIPT, 100_000
    )


def test_an_accepted_answer_takes_the_canonical_spelling():
    request = {
        "participants": [{"speakerId": "H_2", "name": "Jane Doe", "variants": ["Jane Dough"]}]
    }
    result = {
        "status": s.SUMMARIZED,
        "description": "Jane Dough defended the budget.",
        "persons": [{"personId": "p", "summary": "jane dough spoke."}],
        "contribution": {"note": "by Jane Dough"},
    }
    out = s.canonical_result(result, request)
    assert out["description"] == "Jane Doe defended the budget."
    assert out["persons"][0]["summary"] == "Jane Doe spoke."
    assert out["contribution"] == {"note": "by Jane Doe"}
    assert s.canonical_result(s.skipped("x"), request)["description"] is None


def test_canonical_text_replaces_whole_words_and_leaves_the_name_alone():
    request = {
        "participants": [
            {"speakerId": "H_2", "name": "Sarah Jones", "variants": ["Sarah", "Sara Jones"]},
            {"speakerId": "H_3", "name": "Ed Balls", "variants": ["Ed"]},
        ]
    }
    text = "Sarah Jones told Sara Jones fans that Sarah was right."
    assert (
        s.canonical_text(text, request)
        == "Sarah Jones told Sarah Jones fans that Sarah Jones was right."
    )
    # A one-token variant never splices into an unrelated word.
    assert s.canonical_text("Ed on education and the Sarahan dust", request) == (
        "Ed Balls on education and the Sarahan dust"
    )
    assert s.canonical_text("Sarah's view", request) == "Sarah Jones's view"
    # Idempotent: replaying the rewrite changes nothing.
    once = s.canonical_text(text, request)
    assert s.canonical_text(once, request) == once


# ---------------------------------------------------------------- 1.3.0: trim and title


def test_an_answer_one_sentence_too_long_is_trimmed_to_the_limit():
    four = DESCRIPTION + " She said the review would include household energy bills."
    answer = _answer(description=four + " She said the review would report in March.")
    reasons = s.rejection_reasons(answer, REQUEST)
    assert reasons == ["too_many_sentences"]
    trimmed = s.trimmed_answer(answer, reasons, REQUEST)
    assert trimmed is not None and trimmed["description"] == four
    assert s.rejection_reasons(trimmed, REQUEST) == []


def test_a_trim_never_rescues_another_fault():
    five = DESCRIPTION + " She said more on pay. She said more on energy."
    answer = _answer(description=five, participants=[])
    reasons = s.rejection_reasons(answer, REQUEST)
    assert "participant_missing_summary" in reasons
    assert s.trimmed_answer(answer, reasons, REQUEST) is None


def test_trim_keeps_initials_and_titles_inside_a_sentence():
    text = "Dr. Jane Doe of the U.S. Treasury spoke. She said A. B. Smith agreed. Third. Fourth."
    assert (
        s.trim_sentences(text, 2)
        == "Dr. Jane Doe of the U.S. Treasury spoke. She said A. B. Smith agreed."
    )


def test_the_title_is_optional_and_checked():
    assert s.rejection_reasons(_answer(title="Jane Doe on the budget and pay"), REQUEST) == []
    assert s.title_of(_answer(title="  Jane Doe on the budget and pay.  ")) == (
        "Jane Doe on the budget and pay"
    )
    assert s.title_of(_answer()) is None
    assert s.title_of(_answer(title="JANE DOE ON THE BUDGET")) is None
    assert s.title_of(_answer(title="N/A")) is None
    assert s.title_of(_answer(title="x" * (s.TITLE_MAX + 1))) is None


def test_a_titled_result_names_the_upsert_and_is_canonical():
    result = {**_summarized(), "title": "Jane Doe on the budget"}
    out = s.apply_result(_actions("upsert"), "a17", result)
    assert out[0]["entity"]["name"] == "Jane Doe on the budget"
    assert "name" not in out[2]["entity"]  # another seq
    assert out[3]["result"]["title"] == "Jane Doe on the budget"
    untitled = s.apply_result(_actions("upsert"), "a17", _summarized())
    assert "name" not in untitled[0]["entity"]
