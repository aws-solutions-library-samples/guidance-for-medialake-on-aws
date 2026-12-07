"""reconcile-live-partition's domain: clip, match, split, merge, settle, actions, acknowledge.

Pure functions, so no fakes. The golden replay feeds hour 09 of the live test source
(``fixtures/hour09.json``: cue timings, window speaker labels and the whole-hour
partition, no text) window by window through ``decide_run``, with each run's partition cut
from the recorded whole-hour partition, and checks the hour ends as the whole-hour run
segmented it.
"""

from __future__ import annotations

import copy
import json
import pathlib
import random
from typing import Any

import pytest
import reconcile as r

FIXTURE = json.loads((pathlib.Path(__file__).parent / "fixtures" / "hour09.json").read_text())
CUES: list[list[Any]] = FIXTURE["cues"]
REFERENCE: list[list[Any]] = FIXTURE["segments"]
HOUR_END = FIXTURE["hour_end_ms"]


def _hour(**fields: Any) -> dict[str, Any]:
    base = {
        "schema": "live-hour/1",
        "hour_asset_id": "hour-1",
        "source_asset_id": "source-1",
        "status": "open",
        "hour_end_ms": None,
        "segments": [],
        "next_seq": 1,
        "settled_until_ms": 0,
        "processed_until_ms": 0,
        "window_ordinal": 0,
        "outbox": {"seq": 0, "pending": [], "failed": []},
        "speakers": {},
    }
    base.update(fields)
    return base


def _item(start_ms: int, end_ms: int, kind: str = "interview", *, open_: bool = False, **kw):
    return {
        "start_time": r.fmt_hms(start_ms),
        "end_time": r.fmt_hms(end_ms),
        "kind": kind,
        "subject": kw.pop("subject", f"Subject at {start_ms}"),
        "boundary_reason": "A turn to a new subject",
        "participants": kw.pop(
            "participants", [{"speaker_id": "w01_spk_0"}, {"speaker_id": "w01_spk_1"}]
        ),
        "open": open_,
        **kw,
    }


def _open(seq: int, start_ms: int, end_ms: int, *, held: int = 1, ended: bool = False, **kw):
    return {
        "seq": seq,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "kind": kw.pop("kind", "interview"),
        "participants": kw.pop(
            "participants", [{"speaker_id": "w01_spk_0"}, {"speaker_id": "w01_spk_1"}]
        ),
        "status": kw.pop("status", "open"),
        "held": held,
        "ended_flag": ended,
        "entity": kw.pop("entity", {"minted": False, "mint_key": None, "status": None}),
        **kw,
    }


def _bounds(hour: dict[str, Any]) -> list[tuple[int, int, str]]:
    return [(s["start_ms"], s["end_ms"], s["kind"]) for s in hour["segments"]]


# ---------------------------------------------------------------------------- parsing


def test_times_parse_and_format_as_cues_write_them():
    assert r.parse_ms("00:01:31.002") == 91_002
    assert r.parse_ms("91.002") == 91_002
    assert r.parse_ms("x") is None
    assert r.fmt_hms(3_600_000) == "01:00:00.000"


def test_a_segment_that_does_not_parse_is_dropped():
    parts = r.parse_partition([_item(0, 60_000), {"start_time": "x", "end_time": "x"}])
    assert [(p.start_ms, p.end_ms) for p in parts] == [(0, 60_000)]


# ---------------------------------------------------------------------------- clip


def test_settled_segments_are_fixed_and_a_crossing_one_is_clipped():
    parts = r.parse_partition([_item(0, 30_000), _item(30_000, 90_000), _item(90_000, 120_000)])
    clipped = r.clip(parts, 60_000)
    assert [(p.start_ms, p.end_ms) for p in clipped] == [(60_000, 90_000), (90_000, 120_000)]


def test_a_short_clipped_remnant_is_folded_into_the_next_segment():
    parts = r.parse_partition([_item(0, 62_000), _item(62_000, 120_000)])
    clipped = r.clip(parts, 60_000)
    assert [(p.start_ms, p.end_ms) for p in clipped] == [(60_000, 120_000)]


# ---------------------------------------------------------------------------- match, split, merge


def test_a_matched_segment_keeps_its_seq_and_counts_a_hold():
    hour = _hour(segments=[_open(4, 0, 60_000, held=1)], next_seq=5)
    result = r.decide_run(hour, [_item(0, 90_000, open_=True)], head_ms=90_000, finalize=False,
                          mode="shadow")  # fmt: skip
    (segment,) = result.hour["segments"]
    assert segment["seq"] == 4 and segment["held"] == 2 and segment["end_ms"] == 90_000


def test_a_start_moved_past_the_tolerance_restarts_the_hold():
    hour = _hour(segments=[_open(1, 0, 60_000, held=3)], next_seq=2)
    result = r.decide_run(hour, [_item(10_000, 90_000)], head_ms=90_000, finalize=False,
                          mode="shadow")  # fmt: skip
    assert result.hour["segments"][0]["held"] == 1


def test_one_open_segment_split_in_two_keeps_its_seq_on_the_earlier():
    hour = _hour(segments=[_open(1, 0, 120_000)], next_seq=2)
    result = r.decide_run(
        hour, [_item(0, 60_000), _item(60_000, 120_000)], head_ms=120_000, finalize=False,
        mode="shadow",
    )  # fmt: skip
    assert [s["seq"] for s in result.hour["segments"]] == [1, 2]
    assert result.split == [2]


def test_two_open_segments_merged_into_one_keep_the_lower_seq():
    hour = _hour(segments=[_open(1, 0, 60_000), _open(2, 60_000, 120_000)], next_seq=3)
    result = r.decide_run(hour, [_item(0, 120_000)], head_ms=120_000, finalize=False,
                          mode="shadow")  # fmt: skip
    assert [s["seq"] for s in result.hour["segments"]] == [1]
    assert result.merged == [{"seq": 2, "into": 1}]


def test_an_open_segment_nothing_overlaps_is_retracted():
    hour = _hour(segments=[_open(1, 0, 60_000), _open(2, 200_000, 260_000)], next_seq=3)
    result = r.decide_run(hour, [_item(0, 120_000)], head_ms=120_000, finalize=False,
                          mode="shadow")  # fmt: skip
    assert result.retracted == [2]


# ---------------------------------------------------------------------------- settle


def test_a_segment_settles_once_the_next_one_held_settle_k_runs():
    hour = _hour(segments=[_open(1, 0, 60_000, held=2), _open(2, 60_000, 90_000, held=1)])
    items = [_item(0, 60_000), _item(60_000, 120_000, open_=True)]
    result = r.decide_run(hour, items, head_ms=120_000, finalize=False, mode="shadow")
    assert result.settled_now == [1]
    assert result.hour["settled_until_ms"] == 60_000
    assert [s["status"] for s in result.hour["segments"]] == ["settled", "open"]


def test_a_segment_the_model_marked_ended_settles_one_run_sooner():
    hour = _hour(segments=[_open(1, 0, 60_000, ended=True)], next_seq=2)
    items = [_item(0, 60_000), _item(60_000, 120_000, open_=True)]
    result = r.decide_run(hour, items, head_ms=120_000, finalize=False, mode="shadow")
    assert result.settled_now == [1]


def test_without_a_hold_nothing_settles():
    hour = _hour(segments=[_open(1, 0, 60_000)], next_seq=2)
    items = [_item(0, 60_000), _item(60_000, 120_000, open_=True)]
    result = r.decide_run(hour, items, head_ms=120_000, finalize=False, mode="shadow")
    assert result.settled_now == []
    assert result.hour["segments"][0]["ended_flag"] is False


def test_the_last_segment_records_the_models_ended_flag():
    result = r.decide_run(_hour(), [_item(0, 60_000, open_=False)], head_ms=60_000,
                          finalize=False, mode="shadow")  # fmt: skip
    assert result.hour["segments"][0]["ended_flag"] is True


def test_a_finalize_settles_everything_at_the_hours_end():
    hour = _hour(hour_end_ms=3_600_000, segments=[_open(1, 3_000_000, 3_500_000)], next_seq=2)
    result = r.decide_run(hour, [_item(3_000_000, 3_590_000, open_=True)], head_ms=3_600_000,
                          finalize=True, mode="shadow")  # fmt: skip
    (segment,) = result.hour["segments"]
    assert segment["status"] == "settled" and segment["end_ms"] == 3_600_000
    assert result.hour["status"] == "finalizing"


def test_the_run_moves_processed_until_to_its_head():
    result = r.decide_run(_hour(processed_until_ms=60_000), [_item(0, 120_000)],
                          head_ms=120_000, finalize=False, mode="shadow")  # fmt: skip
    assert result.hour["processed_until_ms"] == 120_000
    assert result.hour["window_ordinal"] == 1


# ---------------------------------------------------------------------------- actions


def _settling_hour() -> dict[str, Any]:
    return _hour(segments=[_open(1, 0, 120_000, held=2), _open(2, 120_000, 150_000)], next_seq=3)


def _settling_items() -> list[dict[str, Any]]:
    return [_item(0, 120_000), _item(120_000, 180_000, open_=True)]


def test_shadow_emits_no_action():
    result = r.decide_run(_settling_hour(), _settling_items(), head_ms=180_000, finalize=False,
                          mode="shadow")  # fmt: skip
    assert result.settled_now == [1] and result.actions == []
    assert result.hour["outbox"]["pending"] == []


def test_decide_mints_a_settled_interview_as_final():
    result = r.decide_run(_settling_hour(), _settling_items(), head_ms=180_000, finalize=False,
                          mode="decide")  # fmt: skip
    action, participants, summarize = result.actions
    assert action["id"] == "a1" and action["kind"] == "upsert_interview"
    assert participants["kind"] == "set_participants" and participants["dependsOn"] == ["a1"]
    assert summarize["kind"] == "summarize_interview" and summarize["dependsOn"] == ["a1"]
    entity = action["entity"]
    assert entity["mintKey"] == "live-interview:hour-1:1"
    assert entity["externalIds"] == {"medialake:interview": "hour-1:1"}
    assert entity["metadata"]["analysisStatus"] == "final"
    assert entity["metadata"]["closedReason"] == "complete"
    assert entity["metadata"]["startTime"] == "00:00:00.000"
    assert entity["metadata"]["endTime"] == "00:02:00.000"
    assert entity["metadata"]["summaryStatus"] == "pending"
    assert "summaryReason" not in entity["metadata"]
    assert result.hour["outbox"]["pending"] == [action, participants, summarize]
    assert result.hour["segments"][0]["entity"]["minted"] is True


def test_a_live_run_mints_what_a_shadow_run_settled():
    """a test deployment 08:00Z: seq 3 and 6 settled while the pipeline ran in shadow and were
    never minted once it went live, because a settled segment is never revisited."""
    shadow = r.decide_run(_settling_hour(), _settling_items(), head_ms=180_000, finalize=False,
                          mode="shadow")  # fmt: skip
    assert shadow.settled_now == [1] and shadow.actions == []
    items = [_item(120_000, 240_000, open_=True)]
    live = r.decide_run(shadow.hour, items, head_ms=240_000, finalize=False, mode="decide")
    kinds = [(a["kind"], a.get("seq")) for a in live.actions]
    assert ("upsert_interview", 1) in kinds and ("set_participants", 1) in kinds
    upsert = next(a for a in live.actions if a["kind"] == "upsert_interview")
    assert upsert["entity"]["metadata"]["analysisStatus"] == "final"
    assert upsert["entity"]["metadata"]["closedReason"] == "complete"
    settled = next(s for s in live.hour["segments"] if s["seq"] == 1)
    assert settled["status"] == "settled" and settled["entity"]["minted"] is True
    # Minted once: the next run emits nothing more for it.
    again = r.decide_run(live.hour, items, head_ms=300_000, finalize=False, mode="decide")
    assert not [a for a in again.actions if a.get("seq") == 1]


def test_finalize_and_a_close_mint_a_settled_interview_that_was_never_minted():
    settled = _open(1, 0, 120_000, status="settled", held=2)
    for run in (
        lambda h: r.decide_run(
            h, [_item(120_000, 180_000, "monologue")], head_ms=180_000, finalize=True, mode="decide"
        ),  # fmt: skip
        lambda h: r.close_run(h, reason="stalled", mode="decide"),
    ):
        hour = _hour(segments=[copy.deepcopy(settled), _open(2, 120_000, 150_000, kind="monologue")],
                     next_seq=3, settled_until_ms=120_000, processed_until_ms=180_000,
                     hour_end_ms=180_000)  # fmt: skip
        result = run(hour)
        upserts = [a for a in result.actions if a["kind"] == "upsert_interview"]
        assert [a["seq"] for a in upserts] == [1]
        assert upserts[0]["entity"]["metadata"]["closedReason"] == "complete"


def test_shadow_never_mints_a_settled_interview():
    settled = _open(1, 0, 120_000, status="settled", held=2)
    hour = _hour(segments=[settled], next_seq=2, settled_until_ms=120_000)
    result = r.decide_run(hour, [_item(120_000, 180_000, open_=True)], head_ms=180_000,
                          finalize=True, mode="shadow")  # fmt: skip
    assert result.actions == []


def test_an_interview_below_the_minimum_is_not_minted():
    hour = _hour(segments=[_open(1, 0, 30_000, held=2), _open(2, 30_000, 150_000)], next_seq=3)
    items = [_item(0, 30_000), _item(30_000, 180_000, open_=True)]
    result = r.decide_run(hour, items, head_ms=180_000, finalize=False, mode="decide")
    assert result.settled_now == [1] and result.actions == []


def test_on_open_mints_live_and_closes_at_the_settle():
    hour = _hour(next_seq=1)
    first = r.decide_run(hour, [_item(0, 90_000, open_=True)], head_ms=90_000, finalize=False,
                         mode="decide", policy_overrides={"provisional": "on_open"})  # fmt: skip
    (upsert,) = first.actions
    assert upsert["entity"]["metadata"]["analysisStatus"] == "live"
    assert "endTime" not in upsert["entity"]["metadata"]  # 1.2.0: absent, never null
    hour = first.hour
    hour["segments"][0].update({"held": 2, "ended_flag": True})
    second = r.decide_run(
        hour, [_item(0, 120_000), _item(120_000, 180_000, open_=True)], head_ms=180_000,
        finalize=False, mode="decide", policy_overrides={"provisional": "on_open"},
    )  # fmt: skip
    kinds = [a["kind"] for a in second.actions]
    assert "close_interview" in kinds
    close = next(a for a in second.actions if a["kind"] == "close_interview")
    assert close["entityRef"] == {"mintKey": "live-interview:hour-1:1"}
    assert close["metadata"]["analysisStatus"] == "final"


def test_on_open_mints_live_at_first_sight_and_archives_one_that_ends_short():
    """The live entity no longer waits for 60 s of the interview (180 s): it is
    minted the first run a two-speaker interview is seen, and archived, closed final,
    when it settles below the minimum."""
    on_open = {"provisional": "on_open"}
    first = r.decide_run(_hour(next_seq=1), [_item(0, 20_000, open_=True)], head_ms=20_000,
                         finalize=False, mode="decide", policy_overrides=on_open)  # fmt: skip
    (upsert,) = first.actions
    assert upsert["kind"] == "upsert_interview"
    assert upsert["entity"]["metadata"]["analysisStatus"] == "live"
    hour = first.hour
    hour["segments"][0].update({"held": 2, "ended_flag": True})
    second = r.decide_run(
        hour, [_item(0, 40_000), _item(40_000, 180_000, "monologue", open_=True)],
        head_ms=180_000, finalize=False, mode="decide", policy_overrides=on_open,
    )  # fmt: skip
    archive = next(a for a in second.actions if a["kind"] == "archive_interview")
    assert archive["metadata"]["analysisStatus"] == "final"


def test_on_open_never_mints_a_one_speaker_segment():
    one = [_item(0, 20_000, open_=True, participants=[{"speaker_id": "w01_spk_0"}])]
    result = r.decide_run(_hour(next_seq=1), one, head_ms=20_000, finalize=False, mode="decide",
                          policy_overrides={"provisional": "on_open"})  # fmt: skip
    assert result.actions == []


def test_a_minted_segment_that_merges_or_is_retracted_is_merged_or_archived():
    minted = {"minted": True, "mint_key": "live-interview:hour-1:2", "status": "live"}
    hour = _hour(
        segments=[
            _open(1, 0, 60_000, entity={"minted": True, "mint_key": "live-interview:hour-1:1",
                                        "status": "live"}),
            _open(2, 60_000, 120_000, entity=minted),
            _open(3, 300_000, 360_000, entity={**minted, "mint_key": "live-interview:hour-1:3"}),
        ],
        next_seq=4,
    )  # fmt: skip
    result = r.decide_run(hour, [_item(0, 120_000, open_=True)], head_ms=120_000,
                          finalize=False, mode="decide",
                          policy_overrides={"provisional": "on_open"})  # fmt: skip
    kinds = {a["kind"]: a for a in result.actions}
    assert kinds["merge_interview"]["entityRef"] == {"mintKey": "live-interview:hour-1:2"}
    assert kinds["merge_interview"]["into"] == {"mintKey": "live-interview:hour-1:1"}
    assert kinds["archive_interview"]["entityRef"] == {"mintKey": "live-interview:hour-1:3"}
    # Archiving leaves analysisStatus alone, so a live loser is closed on the way out
    # (it read live on a final hour on a test deployment).
    assert kinds["merge_interview"]["metadata"]["analysisStatus"] == "final"
    assert kinds["archive_interview"]["metadata"]["analysisStatus"] == "final"
    assert kinds["archive_interview"]["metadata"]["endTime"]


def test_a_live_interview_that_settles_as_something_else_is_archived():
    # Found on a test deployment: minted live under on_open, then re-read as a monologue; it settled
    # with no close or archive and stayed live on a final hour.
    minted = {"minted": True, "mint_key": "live-interview:hour-1:1", "status": "live"}
    hour = _hour(
        segments=[_open(1, 0, 600_000, kind="monologue", participants=[], entity=minted)],
        next_seq=2, processed_until_ms=600_000, hour_end_ms=600_000,
    )  # fmt: skip
    result = r.close_run(hour, reason="complete", mode="decide",
                         policy_overrides={"provisional": "on_open"})  # fmt: skip
    archives = [a for a in result.actions if a["kind"] == "archive_interview"]
    assert [a["entityRef"] for a in archives] == [{"mintKey": "live-interview:hour-1:1"}]
    assert archives[0]["metadata"]["analysisStatus"] == "final"
    assert result.hour["segments"][0]["entity"]["status"] == "archived"


def test_action_ids_continue_the_outbox_sequence():
    hour = _settling_hour()
    hour["outbox"] = {
        "seq": 40,
        "pending": [{"id": "a40", "kind": "upsert_interview"}],
        "failed": [],
    }
    result = r.decide_run(hour, _settling_items(), head_ms=180_000, finalize=False, mode="decide")
    # The interview upsert, then its participants (the contains-interview link), then
    # 1.4.0's summary of the now final interview.
    assert [a["id"] for a in result.hour["outbox"]["pending"]] == ["a40", "a41", "a42", "a43"]


def test_named_speakers_are_remembered_for_the_next_prompt():
    items = [_item(0, 60_000, participants=[
        {"speaker_id": "w01_spk_0", "name": "Dana Example", "role": "Economist",
         "name_on_screen_origin": "own_turn"},
        {"speaker_id": "w01_spk_1", "name": None},
    ])]  # fmt: skip
    result = r.decide_run(_hour(), items, head_ms=60_000, finalize=False, mode="shadow")
    speakers = result.hour["speakers"]
    assert speakers["w01_spk_0"]["name"] == "Dana Example"
    assert speakers["w01_spk_0"]["name_source"] == "own_turn"
    assert "name" not in speakers["w01_spk_1"]


def test_a_card_kept_beside_a_different_spoken_name_is_not_name_evidence():
    items = [_item(0, 60_000, participants=[
        {"speaker_id": "w01_spk_0", "name": "Alex Rodriguez", "name_on_screen": "Alex Kokcharov",
         "name_on_screen_origin": "own_turn"},
        {"speaker_id": "w01_spk_1", "name": "Sonali Basak", "name_on_screen": "SONALI BASAK",
         "name_on_screen_origin": "own_turn"},
    ])]  # fmt: skip
    result = r.decide_run(_hour(), items, head_ms=60_000, finalize=False, mode="shadow")
    speakers = result.hour["speakers"]
    assert speakers["w01_spk_0"]["name_source"] == "transcript"
    assert speakers["w01_spk_1"]["name_source"] == "own_turn"


def _hosted(seq: int, start_ms: int, end_ms: int) -> dict:
    return _open(
        seq, start_ms, end_ms, held=3, status="settled",
        participants=[{"speaker_id": "H2", "name": None, "side": "host"},
                      {"speaker_id": f"H{10 + seq}", "name": f"Guest Number{seq}",
                       "side": "guest"}],
    )  # fmt: skip


def _carded_host(**extra) -> list[dict]:
    return [
        _item(400_000, 520_000, participants=[
            {"speaker_id": "H2", "name": "Mia Regulator", "name_on_screen": "Mia Regulator",
             "name_on_screen_origin": "own_turn", "name_source": "lower_third",
             "affiliation": "Regulatory Agency", "affiliation_source": "lower_third",
             "side": "host", **extra},
            {"speaker_id": "H30", "name": "Ola Founder", "side": "guest"},
        ]),
        _item(520_000, 560_000, "monologue", participants=[], open_=True),
    ]  # fmt: skip


def test_a_late_card_on_a_host_voice_does_not_name_it():
    """1.8.3: the interviewer hosted two interviews unnamed; a card read on their turn in
    the third names the person they talk about, not them (a test deployment, hour G)."""
    hour = _hour(
        segments=[_hosted(1, 0, 180_000), _hosted(2, 200_000, 380_000)],
        next_seq=3, settled_until_ms=380_000, processed_until_ms=380_000,
    )  # fmt: skip
    result = r.decide_run(hour, _carded_host(), head_ms=560_000, finalize=False, mode="shadow")
    assert result.hour["speakers"]["H2"].get("name") is None
    segment = next(s for s in result.hour["segments"] if s["start_ms"] == 400_000)
    host = next(p for p in segment["participants"] if p["speaker_id"] == "H2")
    assert host["name"] is None
    assert "name_on_screen" not in host and "affiliation" not in host
    assert {
        "name": "Mia Regulator",
        "role": None,
        "affiliation": "Regulatory Agency",
        "moved_from": "participants",
        "reason": "host_card",
    } in segment["mentioned_people"]


def test_a_host_card_with_a_spoken_name_or_early_in_the_hour_names_the_voice():
    spoken = _hour(
        segments=[_hosted(1, 0, 180_000), _hosted(2, 200_000, 380_000)],
        next_seq=3, settled_until_ms=380_000, processed_until_ms=380_000,
    )  # fmt: skip
    result = r.decide_run(
        spoken,
        _carded_host(name_as_spoken="Mia Regulator"),
        head_ms=560_000, finalize=False, mode="shadow",
    )  # fmt: skip
    assert result.hour["speakers"]["H2"]["name"] == "Mia Regulator"
    assert result.hour["speakers"]["H2"]["name_source"] == "own_turn"
    early = _hour(
        segments=[_hosted(1, 0, 180_000)],
        next_seq=2, settled_until_ms=180_000, processed_until_ms=380_000,
    )  # fmt: skip
    result = r.decide_run(early, _carded_host(), head_ms=560_000, finalize=False, mode="shadow")
    assert result.hour["speakers"]["H2"]["name"] == "Mia Regulator"


# ---------------------------------------------------------------------------- readings


def test_readings_are_keyed_by_time_and_speaker_and_a_repeat_changes_nothing():
    frames = [{"time": 125.0, "speaker_id": "w03_spk_1", "frameUri": "s3://b/k",
               "analysis": {"nameCard": True, "name": "Dana Example", "raw": "x"}}]  # fmt: skip
    entries = r.reading_entries(frames)
    assert entries == {
        "125000:w03_spk_1": {
            "t_ms": 125_000,
            "window": "w03",
            "local_speaker": "w03_spk_1",
            "analysis": {"nameCard": True, "name": "Dana Example"},
        }
    }
    sentinel = object()
    body = r.merge_readings(None, entries, sentinel)
    assert r.merge_readings(body, entries, sentinel) is sentinel


# ---------------------------------------------------------------------------- acknowledge


def _with_pending(*actions: dict[str, Any], status: str = "open") -> dict[str, Any]:
    return _hour(status=status, outbox={"seq": 9, "pending": list(actions), "failed": []})


def test_applied_actions_leave_the_outbox():
    hour = _with_pending({"id": "a1", "kind": "upsert_interview"}, {"id": "a2", "kind": "x"})
    out, dead, finalized = r.acknowledge(hour, ["a1"], [], now="t")
    assert [a["id"] for a in out["outbox"]["pending"]] == ["a2"]
    assert dead == [] and finalized is False


def test_a_failed_action_counts_attempts_then_moves_with_its_dependants():
    hour = _with_pending(
        {"id": "a1", "kind": "upsert_interview", "attempts": 2},
        {"id": "a2", "kind": "set_participants", "dependsOn": ["a1"]},
        {"id": "a3", "kind": "upsert_interview"},
    )
    out, dead, _ = r.acknowledge(hour, [], [{"id": "a1", "status": 400, "code": "ENTITY_X"}],
                                 now="t")  # fmt: skip
    assert [a["id"] for a in dead] == ["a1", "a2"]
    assert dead[0]["attempts"] == 3 and dead[0]["last_error"] == "400 ENTITY_X"
    assert dead[1]["last_error"] == "dependency_failed"
    assert [a["id"] for a in out["outbox"]["pending"]] == ["a3"]
    assert [a["id"] for a in out["outbox"]["failed"]] == ["a1", "a2"]


def test_a_first_failure_stays_pending_with_its_error():
    hour = _with_pending({"id": "a1", "kind": "upsert_interview"})
    out, dead, _ = r.acknowledge(hour, [], [{"id": "a1", "status": 404, "code": "NOT_FOUND"}],
                                 now="t")  # fmt: skip
    assert dead == []
    assert out["outbox"]["pending"][0]["attempts"] == 1


def test_a_finalizing_hour_is_committed_final():
    out, dead, finalized = r.acknowledge(_with_pending(status="finalizing"), [], [], now="t")
    assert finalized is True and out["status"] == "final" and dead == []


# ---------------------------------------------------------------------------- golden replay


def _reference_of(start_ms: int) -> int:
    return next(i for i, (a, b, _k, _p) in enumerate(REFERENCE) if a <= start_ms < b)


def _tail_start(hour: dict[str, Any]) -> int:
    """live-hour-advance-prepare's rule."""
    segments = hour["segments"]
    opened = [s["start_ms"] for s in segments if s["status"] == "open"]
    if opened:
        return min(opened)
    settled = [s for s in segments if s["status"] == "settled"]
    return max(settled, key=lambda s: s["start_ms"])["start_ms"] if settled else 0


def recorded_partition(hour: dict[str, Any], head_ms: int) -> list[dict[str, Any]]:
    """The tail partition a model agreeing with the whole-hour reference returns.

    The tail is prepare's (from the oldest open segment, cues ending by the head); its
    cues are grouped by the reference segment they start in, and the last group is open
    while its reference segment runs past the head.
    """
    tail = [c for c in CUES if c[0] >= _tail_start(hour) and c[1] <= head_ms]
    groups: list[list[int]] = []
    for start, end, _speaker in tail:
        index = _reference_of(start)
        if groups and groups[-1][0] == index:
            groups[-1][2] = end
        else:
            groups.append([index, start, end])
    items = []
    for position, (index, start, end) in enumerate(groups):
        ref_start, ref_end, kind, speakers = REFERENCE[index]
        items.append(
            _item(
                start,
                end,
                kind,
                open_=position == len(groups) - 1 and ref_end > head_ms,
                subject=f"Segment {index}",
                participants=[{"speaker_id": s, "name": None} for s in speakers],
            )
        )
    return items


def replay(heads: list[int], mode: str = "shadow") -> dict[str, Any]:
    """Runs at ``heads`` (single flight: one at a time), then the finalize run.

    A head at or behind the hour's progress is a duplicate or late delivery; the node
    exits as a no-op there, which is what the replay does.
    """
    hour = _hour(hour_end_ms=HOUR_END, complete_seen=True)
    for head in heads:
        if head <= hour["processed_until_ms"]:
            continue
        hour = r.decide_run(
            hour, recorded_partition(hour, head), head_ms=head, finalize=False, mode=mode
        ).hour
    return r.decide_run(
        hour, recorded_partition(hour, HOUR_END), head_ms=HOUR_END, finalize=True, mode=mode
    ).hour


WINDOW_HEADS = list(range(60_000, HOUR_END + 1, 60_000))


def test_golden_replay_of_hour_09_segments_the_hour_as_the_whole_hour_run():
    hour = replay(WINDOW_HEADS)
    assert _bounds(hour) == [(a, b, k) for a, b, k, _p in REFERENCE]
    assert all(s["status"] == "settled" for s in hour["segments"])
    assert hour["status"] == "finalizing" and hour["settled_until_ms"] == HOUR_END
    interviews = [s for s in hour["segments"] if s["kind"] == "interview"]
    assert len(interviews) == sum(1 for _a, _b, k, _p in REFERENCE if k == "interview")
    for segment, (_a, _b, _k, speakers) in zip(hour["segments"], REFERENCE, strict=True):
        assert [p["speaker_id"] for p in segment["participants"]] == speakers


def test_golden_replay_in_decide_mode_mints_each_qualifying_interview_once():
    hour = replay(WINDOW_HEADS, mode="decide")
    upserts = [a for a in hour["outbox"]["pending"] if a["kind"] == "upsert_interview"]
    keys = [a["entity"]["mintKey"] for a in upserts]
    assert len(keys) == len(set(keys))
    qualifying = [
        (a, b)
        for a, b, kind, speakers in REFERENCE
        if kind == "interview" and len(set(speakers)) >= 2 and b - a >= 60_000
    ]
    assert len(upserts) == len(qualifying)
    assert all(a["entity"]["metadata"]["analysisStatus"] == "final" for a in upserts)


@pytest.mark.parametrize("seed", range(8))
def test_any_order_single_flight_allows_with_duplicates_ends_the_same(seed):
    """Coalesced runs (one run covering several windows), duplicate and late deliveries."""
    rng = random.Random(seed)
    heads = [h for h in WINDOW_HEADS if rng.random() < 0.6]
    heads += rng.sample(WINDOW_HEADS, 10)  # re-sent commits, some late
    heads.sort(key=lambda h: h + rng.choice([0, 0, 0, -120_000, 60_000]))
    assert _bounds(replay(heads)) == _bounds(replay(WINDOW_HEADS))


# ---------------------------------------------------------------------------- ad breaks


def _host_guest(**kw):
    return [{"speaker_id": "H1"}, {"speaker_id": kw.pop("guest", "H2")}]


def test_an_interview_resumed_after_an_ad_break_is_one_interview_with_its_parts():
    items = [
        _item(0, 300_000, participants=_host_guest()),
        _item(300_000, 420_000, "ad_break", participants=[]),
        _item(420_000, 700_000, participants=_host_guest(), resumes_interview=True),
        _item(700_000, 760_000, "monologue", participants=[], open_=True),
    ]
    parts = r.join_across_breaks(r.parse_partition(items))
    assert [(p.start_ms, p.end_ms, p.fields["kind"]) for p in parts] == [
        (0, 700_000, "interview"),
        (700_000, 760_000, "monologue"),
    ]
    joined = parts[0].fields
    assert joined["parts"] == [
        {"start_ms": 0, "end_ms": 300_000},
        {"start_ms": 420_000, "end_ms": 700_000},
    ]
    assert joined["breaks"] == [{"start_ms": 300_000, "end_ms": 420_000}]
    assert r.interview_ms({"start_ms": 0, "end_ms": 700_000, **joined}) == 580_000


def test_the_same_two_speakers_after_a_break_resume_without_the_flag():
    items = [
        _item(0, 300_000, participants=_host_guest()),
        _item(300_000, 360_000, "ad_break", participants=[]),
        _item(360_000, 600_000, participants=_host_guest()),
    ]
    assert len(r.join_across_breaks(r.parse_partition(items))) == 1


def test_a_different_guest_after_a_break_is_a_new_interview():
    """11:00Z: Dudley, then Judge, are two interviews."""
    items = [
        _item(0, 300_000, participants=_host_guest(guest="H2")),
        _item(300_000, 360_000, "ad_break", participants=[]),
        _item(360_000, 600_000, participants=_host_guest(guest="H3")),
    ]
    kinds = [p.fields["kind"] for p in r.join_across_breaks(r.parse_partition(items))]
    assert kinds == ["interview", "ad_break", "interview"]


def _panel(*guests: str) -> list[dict]:
    names = {"H2": "Ada Panellist", "H3": "Ben Panellist", "H4": "Cy Panellist"}
    return [{"speaker_id": "H1", "side": "host"}] + [
        {"speaker_id": g, "name": names[g], "side": "guest"} for g in guests
    ]


def test_one_panellist_alone_after_a_break_and_the_panel_back_are_one_interview():
    """1.8.3: a panel, a break, the moderator with one panellist, a short piece by the
    moderator, then the whole panel again (a test deployment, hour G): one interview."""
    story = {"decision": "continues", "story_key": "S1"}
    items = [
        _item(0, 360_000, participants=_panel("H2", "H3", "H4"), story=story),
        _item(360_000, 440_000, "ad_break", participants=[]),
        _item(455_000, 700_000, participants=_panel("H2")),
        # A voice-over (no speaker listed) that the story claim keeps in the panel's story.
        _item(705_000, 735_000, "monologue", participants=[], story=story),
        _item(736_000, 846_000, participants=_panel("H2", "H3", "H4")),
        _item(846_000, 900_000, "monologue", participants=[], open_=True),
    ]
    parts = r.join_across_breaks(r.parse_partition(items))
    assert [(p.start_ms, p.end_ms, p.fields["kind"]) for p in parts] == [
        (0, 846_000, "interview"),
        (846_000, 900_000, "monologue"),
    ]
    assert parts[0].fields["breaks"] == [{"start_ms": 360_000, "end_ms": 440_000}]


def test_a_voice_over_of_another_story_does_not_bridge():
    panel = {"decision": "continues", "story_key": "S1"}
    for story in ({"decision": "continues", "story_key": "S2"}, {"decision": "new"}, {}):
        items = [
            _item(0, 360_000, participants=_panel("H2", "H3"), story=panel),
            _item(365_000, 395_000, "monologue", participants=[], story=story),
            _item(396_000, 600_000, participants=_panel("H2", "H3")),
        ]
        kinds = [p.fields["kind"] for p in r.join_across_breaks(r.parse_partition(items))]
        assert kinds == ["interview", "monologue", "interview"], story


def test_an_unnamed_or_new_guest_alone_after_a_break_is_a_new_interview():
    for after in (
        [{"speaker_id": "H1", "side": "host"}, {"speaker_id": "H2", "side": "guest"}],
        _panel("H2") + [{"speaker_id": "H5", "name": "Dee Newcomer", "side": "guest"}],
    ):
        items = [
            _item(0, 360_000, participants=_panel("H2", "H3", "H4")),
            _item(360_000, 440_000, "ad_break", participants=[]),
            _item(455_000, 700_000, participants=after),
        ]
        kinds = [p.fields["kind"] for p in r.join_across_breaks(r.parse_partition(items))]
        assert kinds == ["interview", "ad_break", "interview"]


def test_a_panellist_with_another_host_after_a_break_is_a_new_interview():
    items = [
        _item(0, 360_000, participants=_panel("H2", "H3", "H4")),
        _item(360_000, 440_000, "ad_break", participants=[]),
        _item(
            455_000,
            700_000,
            participants=[
                {"speaker_id": "H2", "name": "Ada Panellist", "side": "guest"},
                {"speaker_id": "H3", "name": "Ben Panellist", "side": "host"},
            ],
        ),
    ]
    kinds = [p.fields["kind"] for p in r.join_across_breaks(r.parse_partition(items))]
    assert kinds == ["interview", "ad_break", "interview"]


def test_a_break_longer_than_the_limit_joins_nothing():
    items = [
        _item(0, 300_000, participants=_host_guest()),
        _item(300_000, 300_000 + r.MAX_JOIN_BREAK_MS + 1, "ad_break", participants=[]),
        _item(901_000, 1_200_000, participants=_host_guest(), resumes_interview=True),
    ]
    assert len(r.join_across_breaks(r.parse_partition(items))) == 3


def test_a_break_alone_never_settles_the_interview_before_it():
    hour = _hour(
        segments=[
            _open(1, 0, 300_000, held=3, participants=_host_guest()),
            _open(2, 300_000, 360_000, held=3, kind="ad_break", participants=[]),
        ],
        next_seq=3,
    )
    items = [
        _item(0, 300_000, participants=_host_guest()),
        _item(300_000, 400_000, "ad_break", participants=[], open_=True),
    ]
    result = r.decide_run(hour, items, head_ms=400_000, finalize=False, mode="decide")
    assert result.settled_now == [] and result.actions == []


def test_the_interview_settles_once_a_different_segment_after_the_break_has_held():
    hour = _hour(
        segments=[
            _open(1, 0, 300_000, held=3, participants=_host_guest()),
            _open(2, 300_000, 360_000, held=3, kind="ad_break", participants=[]),
            _open(3, 360_000, 420_000, held=1, kind="monologue", participants=[]),
        ],
        next_seq=4,
    )
    items = [
        _item(0, 300_000, participants=_host_guest()),
        _item(300_000, 360_000, "ad_break", participants=[]),
        _item(360_000, 480_000, "monologue", participants=[], open_=True),
    ]
    result = r.decide_run(hour, items, head_ms=480_000, finalize=False, mode="decide")
    assert result.settled_now == [1, 2]
    kinds = [a["kind"] for a in result.actions]
    assert kinds[0] == "upsert_interview"


def test_a_resumed_interview_is_minted_once_with_its_parts_and_the_lane_marks_the_break():
    hour = _hour(
        segments=[
            _open(1, 0, 300_000, held=3, participants=_host_guest()),
            _open(2, 300_000, 420_000, held=2, kind="ad_break", participants=[]),
        ],
        next_seq=3,
    )
    items = [
        _item(0, 300_000, participants=_host_guest()),
        _item(300_000, 420_000, "ad_break", participants=[]),
        _item(420_000, 700_000, participants=_host_guest(), resumes_interview=True),
        _item(700_000, 760_000, "monologue", participants=[], open_=True),
    ]
    first = r.decide_run(hour, items, head_ms=760_000, finalize=False, mode="decide")
    assert first.merged == [{"seq": 2, "into": 1}]
    assert first.settled_now == []  # the monologue after it has not held yet
    final = r.decide_run(first.hour, items, head_ms=780_000, finalize=True, mode="decide")
    upserts = [a for a in final.actions if a["kind"] == "upsert_interview"]
    assert len(upserts) == 1
    md = upserts[0]["entity"]["metadata"]
    assert md["startTime"] == "00:00:00.000" and md["endTime"] == "00:11:40.000"
    assert md["parts"] == [
        {"startTime": "00:00:00.000", "endTime": "00:05:00.000"},
        {"startTime": "00:07:00.000", "endTime": "00:11:40.000"},
    ]
    assert md["breaks"] == [{"startTime": "00:05:00.000", "endTime": "00:07:00.000"}]
    links = [link for a in final.actions if a["kind"] == "set_participants" for link in a["links"]]
    assert links and all(
        link["metadata"].get("parts") == md["parts"]
        for link in links
        if link["relationshipType"] in ("contains-interview", "has-participant")
    )
    rows = final.lane_items
    breaks = [x for x in rows if x.get("kind") == "ad_break"]
    parts = [x for x in rows if x.get("part")]
    assert [b["timeRange"]["start_time"]["value"] for b in breaks] == [300.0]
    assert [(p["part"], p["timeRange"]["start_time"]["value"]) for p in parts] == [
        (1, 0.0),
        (2, 420.0),
    ]


# ------------------------------------------------- 1.7.4: the presenter's piece


def _named_pair(guest: str = "Ruth Porat"):
    return [{"speaker_id": "H3"}, {"speaker_id": "H2", "name": guest, "role": "president"}]


def _porat_items(**monologue: Any) -> list[dict[str, Any]]:
    """Hour 01a22651a3f1 seq 3, 13, 14 and 15: the same interviewer and guest on both sides
    of a 49 s piece about the guest and a promo block."""
    return [
        _item(45_824, 1_146_714, participants=_named_pair()),
        _item(
            1_148_515,
            1_197_654,
            "monologue",
            participants=monologue.pop("participants", []),
            subject=monologue.pop("subject", "Porat profile and AI's effect on jobs"),
            mentioned_people=monologue.pop(
                "mentioned_people", [{"name": "Ruth Porat"}, {"name": "Trump"}]
            ),
            story=monologue.pop("story", {"decision": "continues"}),
        ),
        _item(1_199_615, 1_312_704, "ad_break", participants=[]),
        _item(1_318_814, 1_556_424, participants=list(reversed(_named_pair()))),
    ]


def test_a_piece_about_the_guest_between_two_parts_is_one_interview():
    parts = r.join_across_breaks(r.parse_partition(_porat_items()))
    assert [(p.start_ms, p.end_ms, p.fields["kind"]) for p in parts] == [
        (45_824, 1_556_424, "interview"),
    ]
    joined = parts[0].fields
    # The piece follows the first part directly, so it is drawn in that part.
    assert joined["parts"] == [
        {"start_ms": 45_824, "end_ms": 1_197_654},
        {"start_ms": 1_318_814, "end_ms": 1_556_424},
    ]
    assert joined["breaks"] == [{"start_ms": 1_199_615, "end_ms": 1_312_704}]
    assert {m["name"] for m in joined["mentioned_people"]} >= {"Ruth Porat", "Trump"}


def test_the_piece_by_the_interview_s_own_speaker_bridges_without_naming_the_guest():
    items = _porat_items(
        participants=[{"speaker_id": "H3"}], subject="Markets wrap", mentioned_people=[]
    )
    assert len(r.join_across_breaks(r.parse_partition(items))) == 1


def test_a_piece_about_someone_else_by_another_presenter_still_splits():
    items = _porat_items(
        participants=[{"speaker_id": "H7"}], subject="Markets wrap", mentioned_people=[]
    )
    kinds = [p.fields["kind"] for p in r.join_across_breaks(r.parse_partition(items))]
    assert kinds == ["interview", "monologue", "ad_break", "interview"]


def test_a_piece_that_starts_a_new_story_or_runs_long_splits():
    new_story = _porat_items(story={"decision": "new"})
    assert len(r.join_across_breaks(r.parse_partition(new_story))) == 4
    items = _porat_items()
    start = 1_197_654 - r.MAX_BRIDGE_MONOLOGUE_MS - 1_000
    items[0]["end_time"] = items[1]["start_time"] = r.fmt_hms(start)
    assert len(r.join_across_breaks(r.parse_partition(items))) == 4


def test_a_different_guest_after_the_piece_is_a_new_interview():
    items = _porat_items()
    items[3]["participants"] = [{"speaker_id": "H3"}, {"speaker_id": "H5", "name": "Ann Lee"}]
    kinds = [p.fields["kind"] for p in r.join_across_breaks(r.parse_partition(items))]
    assert kinds == ["interview", "monologue", "ad_break", "interview"]


def test_the_stretch_between_the_parts_stays_inside_the_story_gap():
    parts = r.join_across_breaks(r.parse_partition(_porat_items()), max_gap_ms=60_000)
    assert len(parts) == 4


def test_a_piece_about_the_guest_keeps_the_interview_open_until_after_it_has_held():
    hour = _hour(
        segments=[
            _open(1, 45_824, 1_146_714, held=3, participants=_named_pair()),
            _open(
                2,
                1_148_515,
                1_197_654,
                held=3,
                kind="monologue",
                participants=[],
                subject="Porat profile and AI's effect on jobs",
                mentioned_people=[{"name": "Ruth Porat"}],
            ),
        ],
        next_seq=3,
    )
    items = _porat_items()[:3]
    items[2]["open"] = True
    result = r.decide_run(hour, items, head_ms=1_312_704, finalize=False, mode="decide")
    assert result.settled_now == [] and result.actions == []
    resumed = r.decide_run(
        result.hour, _porat_items(), head_ms=1_556_424, finalize=True, mode="decide"
    )
    upserts = [a for a in resumed.actions if a["kind"] == "upsert_interview"]
    assert len(upserts) == 1
    md = upserts[0]["entity"]["metadata"]
    assert md["startTime"] == "00:00:45.824" and md["endTime"] == "00:25:56.424"


def test_ack_records_the_summary_title_on_its_segment():
    hour = _hour(segments=[_open(3, 0, 600_000, status="settled")])
    actions = [
        {
            "id": "a-1",
            "kind": "summarize_interview",
            "seq": 3,
            "result": {"status": "summarized", "title": "Ruth Porat on  AI and work"},
        },
        {"id": "a-2", "kind": "summarize_interview", "seq": 4, "result": {"status": "skipped"}},
        {"id": "a-3", "kind": "summarize_interview", "seq": 3, "result": {"title": "x"}},
    ]
    out, changed = r.record_titles(hour, actions, ["a-1", "a-2"])
    assert changed == [3] and out["segments"][0]["title"] == "Ruth Porat on AI and work"
    assert "title" not in hour["segments"][0]
    assert r.record_titles(out, actions, ["a-1"])[1] == []
    assert r.record_titles(hour, actions, [])[1] == []


def test_the_lane_headline_and_entity_name_prefer_the_recorded_title():
    segment = _open(3, 0, 600_000, status="settled", subject="Partial subject", title="Whole title")
    hour = _hour(segments=[segment], hour_asset_id="hour-1")
    rows = r.lv.lane_items(hour, 0, 600_000, tenant_id="t-1", meets_minimum=lambda _s: True)
    assert rows[0]["headline"] == "Whole title"
    body = r._interview_entity(hour, segment, "final", "complete", None)
    assert body["name"] == "Whole title"


# ---------------------------------------------------------------------------- 1.4.0 summaries


def _kinds(actions: list[dict[str, Any]]) -> list[str]:
    return [a["kind"] for a in actions]


def test_a_settle_asks_for_one_summary_after_the_links_depending_on_the_upsert():
    hour = _settling_hour()
    hour["segments"][0].update(
        {
            "subject": "Rates and the budget",
            "boundary_reason": "The presenter turns to the guest",
            "participants": [
                {"speaker_id": "H_1", "name": "Ann Host", "role": "presenter"},
                {"speaker_id": "H_2", "name": "Bob Guest", "role": "economist",
                 "affiliation": "Example Bank"},
            ],
            "topics": [{"category": "economy", "description": "interest rates"}],
            "locations": [{"name": "London", "quote": "in London"}],
            "mentioned_people": [{"name": "Carol Minister"}],
        }
    )  # fmt: skip
    hour["resolved"] = {"person:bob guest": "entity-bob"}
    hour["speakers"] = {"H_1": {"name": "Ann Host", "role": "presenter"}}
    items = [
        _item(0, 120_000, subject="Rates and the budget",
              participants=hour["segments"][0]["participants"]),
        _item(120_000, 180_000, open_=True),
    ]  # fmt: skip
    result = r.decide_run(hour, items, head_ms=180_000, finalize=False, mode="decide")
    kinds = _kinds(result.actions)
    assert kinds.count("summarize_interview") == 1
    assert kinds.index("summarize_interview") > kinds.index("set_participants")
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    action = next(a for a in result.actions if a["kind"] == "summarize_interview")
    assert action["seq"] == 1
    assert action["entityRef"] == {"mintKey": "live-interview:hour-1:1"}
    assert action["dependsOn"] == [upsert["id"]]
    assert action["metadata"] == upsert["entity"]["metadata"]
    assert action["metadata"]["summaryStatus"] == "pending"
    assert action["metadata"]["description"] == "A turn to a new subject"
    request = action["request"]
    assert request["subject"] == "Rates and the budget"
    assert request["startMs"] == 0 and request["endMs"] == 120_000
    assert request["parts"] == [{"startMs": 0, "endMs": 120_000}]
    assert request["breaks"] == []
    names = {p["name"]: p for p in request["participants"]}
    assert names["Bob Guest"]["personId"] == "entity-bob"
    assert "personId" not in names["Ann Host"]
    assert request["organizations"] == ["Example Bank"]
    assert request["speakers"]["H_1"]["name"] == "Ann Host"


def test_a_finalize_asks_for_one_summary_per_final_interview():
    hour = _hour(
        hour_end_ms=600_000,
        segments=[_open(1, 0, 200_000, held=1), _open(2, 200_000, 400_000)],
        next_seq=3,
    )
    items = [_item(0, 200_000), _item(200_000, 400_000), _item(400_000, 590_000, open_=True)]
    result = r.decide_run(hour, items, head_ms=600_000, finalize=True, mode="decide")
    summaries = [a for a in result.actions if a["kind"] == "summarize_interview"]
    upserts = [a for a in result.actions if a["kind"] == "upsert_interview"]
    assert sorted(a["seq"] for a in summaries) == sorted(a["seq"] for a in upserts) == [1, 2, 3]
    assert all(a["metadata"]["analysisStatus"] == "final" for a in summaries)


def test_the_backstop_mint_asks_for_a_summary():
    settled = _open(1, 0, 120_000, status="settled", held=2)
    hour = _hour(segments=[settled], next_seq=2, settled_until_ms=120_000)
    result = r.decide_run(hour, [_item(120_000, 180_000, open_=True)], head_ms=180_000,
                          finalize=False, mode="decide")  # fmt: skip
    (summary,) = [a for a in result.actions if a["kind"] == "summarize_interview"]
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    assert summary["seq"] == 1 and summary["dependsOn"] == [upsert["id"]]


def test_an_on_open_live_interview_asks_for_no_summary_until_it_is_final():
    on_open = {"provisional": "on_open"}
    first = r.decide_run(_hour(next_seq=1), [_item(0, 90_000, open_=True)], head_ms=90_000,
                         finalize=False, mode="decide", policy_overrides=on_open)  # fmt: skip
    assert _kinds(first.actions) == ["upsert_interview"]
    assert "summaryStatus" not in first.actions[0]["entity"]["metadata"]
    hour = first.hour
    hour["segments"][0].update({"held": 2, "ended_flag": True})
    second = r.decide_run(
        hour, [_item(0, 120_000), _item(120_000, 180_000, open_=True)], head_ms=180_000,
        finalize=False, mode="decide", policy_overrides=on_open,
    )  # fmt: skip
    close = next(a for a in second.actions if a["kind"] == "close_interview")
    (summary,) = [a for a in second.actions if a["kind"] == "summarize_interview"]
    # Minted in an earlier run, so nothing in this run to wait for.
    assert "dependsOn" not in summary
    assert summary["metadata"] == close["metadata"]
    assert close["metadata"]["summaryStatus"] == "pending"


def test_a_close_asks_for_no_summary_and_records_why():
    hour = _hour(
        segments=[
            _open(1, 0, 120_000, status="settled", held=2, boundary_reason="A turn"),
            _open(2, 120_000, 300_000, boundary_reason="A turn"),
        ],
        next_seq=3, settled_until_ms=120_000, processed_until_ms=300_000, hour_end_ms=600_000,
    )  # fmt: skip
    result = r.close_run(hour, reason="stalled", mode="decide")
    assert "summarize_interview" not in _kinds(result.actions)
    upserts = [a for a in result.actions if a["kind"] == "upsert_interview"]
    assert sorted(a["seq"] for a in upserts) == [1, 2]
    for upsert in upserts:
        metadata = upsert["entity"]["metadata"]
        assert metadata["summaryStatus"] == "not_run"
        assert metadata["summaryReason"] == "closed_without_model"
        assert metadata["description"] == "A turn"


def test_summaries_switched_off_ask_for_none_and_record_disabled():
    result = r.decide_run(_settling_hour(), _settling_items(), head_ms=180_000, finalize=False,
                          mode="decide", summarize=False)  # fmt: skip
    assert _kinds(result.actions) == ["upsert_interview", "set_participants"]
    metadata = result.actions[0]["entity"]["metadata"]
    assert metadata["summaryStatus"] == "skipped" and metadata["summaryReason"] == "disabled"


def test_shadow_asks_for_no_summary():
    result = r.decide_run(_settling_hour(), _settling_items(), head_ms=180_000, finalize=False,
                          mode="shadow")  # fmt: skip
    assert result.actions == []


# ---------------------------------------------------------------------------- 1.5.0 guest start


def _side(host: str = "H1", guest: str = "H2") -> list[dict[str, Any]]:
    return [{"speaker_id": host, "side": "host"}, {"speaker_id": guest, "side": "guest"}]


def _cue(start_ms: int, speaker: str, text: str = "words") -> dict[str, Any]:
    return {"start_time": r.fmt_hms(start_ms), "end_time": r.fmt_hms(start_ms + 3000),
            "speaker_id": speaker, "text": text}  # fmt: skip


def _guest_of(items: list[dict[str, Any]], cues: list[dict[str, Any]]) -> list[Any]:
    parts = r.join_across_breaks(r.parse_partition(items, r.parse_cues(json.dumps(cues))))
    return [p.fields.get("guest_start_ms") for p in parts if p.fields.get("kind") == "interview"]


def test_the_guest_start_is_the_first_cue_of_a_guest():
    items = [_item(10_000, 200_000, participants=_side())]
    cues = [_cue(10_000, "H1"), _cue(14_000, "H1"), _cue(31_500, "H2"), _cue(40_000, "H1")]
    assert _guest_of(items, cues) == [31_500]


def test_a_guest_cue_inside_an_ad_break_is_skipped():
    items = [
        _item(0, 100_000, participants=_side()),
        _item(100_000, 160_000, "ad_break", participants=[]),
        _item(160_000, 300_000, participants=_side(), resumes_interview=True),
    ]
    # The "guest" voice in the break is an advert's; the guest's first turn is after it.
    cues = [_cue(1_000, "H1"), _cue(120_000, "H2"), _cue(170_000, "H2")]
    assert _guest_of(items, cues) == [170_000]


def test_no_guest_cue_no_guest_start():
    items = [_item(0, 200_000, participants=_side())]
    assert _guest_of(items, [_cue(1_000, "H1"), _cue(90_000, "H1")]) == [None]


def test_a_guest_who_speaks_within_two_seconds_leaves_the_start_where_it_is():
    items = [_item(10_000, 200_000, participants=_side())]
    assert _guest_of(items, [_cue(11_900, "H2"), _cue(50_000, "H2")]) == [None]


def test_a_missing_side_counts_as_guest_for_the_guest_start():
    items = [_item(0, 200_000, participants=[{"speaker_id": "H1", "side": "host"},
                                             {"speaker_id": "H2"}])]  # fmt: skip
    assert _guest_of(items, [_cue(0, "H1"), _cue(20_000, "H2")]) == [20_000]


def test_a_joined_interview_keeps_the_first_parts_guest_start():
    items = [
        _item(0, 100_000, participants=_side()),
        _item(100_000, 160_000, "ad_break", participants=[]),
        _item(160_000, 300_000, participants=_side(), resumes_interview=True),
    ]
    cues = [_cue(0, "H1"), _cue(30_000, "H2"), _cue(200_000, "H2")]
    assert _guest_of(items, cues) == [30_000]
    later_only = [_cue(0, "H1"), _cue(200_000, "H2")]
    assert _guest_of(items, later_only) == [200_000]


def test_an_unparsable_transcript_is_none():
    assert r.parse_cues("not json") is None
    assert r.parse_cues('{"a": 1}') is None
    assert r.parse_cues("") is None
    assert r.parse_cues([_cue(0, "H1")])[0]["start_ms"] == 0


def test_the_kept_fields_hold_the_story_claim_and_the_guest_start():
    assert "story" in r.KEPT_FIELDS and "guest_start_ms" in r.KEPT_FIELDS
    claim = {"decision": "new", "story_key": "N1", "title": "Rates decision"}
    hour = _hour()
    cues = r.parse_cues([_cue(0, "H1"), _cue(20_000, "H2")])
    first = r.decide_run(hour, [_item(0, 200_000, open_=True, participants=_side(), story=claim)],
                         head_ms=200_000, finalize=False, mode="shadow", cues=cues)  # fmt: skip
    (segment,) = first.hour["segments"]
    assert segment["story"] == claim and segment["guest_start_ms"] == 20_000
    # A later run without the transcript keeps the guest start an earlier run found.
    again = r.decide_run(first.hour, [_item(0, 260_000, open_=True, participants=_side(),
                                            story=claim)],
                         head_ms=260_000, finalize=False, mode="shadow")  # fmt: skip
    assert again.hour["segments"][0]["guest_start_ms"] == 20_000


def test_the_final_interview_and_its_contains_link_carry_the_guest_start():
    hour = _hour(hour_end_ms=200_000)
    cues = r.parse_cues([_cue(0, "H1"), _cue(20_500, "H2")])
    result = r.decide_run(hour, [_item(0, 200_000, participants=_side())], head_ms=200_000,
                          finalize=True, mode="decide", cues=cues)  # fmt: skip
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    assert upsert["entity"]["metadata"]["guestStartTime"] == "00:00:20.500"
    links = next(a for a in result.actions if a["kind"] == "set_participants")["links"]
    contains = next(x for x in links if x["relationshipType"] == "contains-interview")
    assert contains["metadata"]["guestStartTime"] == "00:00:20.500"
    # Only the contains-interview link carries it; the participant links do not.
    others = [x for x in links if x["relationshipType"] != "contains-interview"]
    assert all("guestStartTime" not in x["metadata"] for x in others)


def test_without_a_transcript_nothing_new_is_computed():
    hour = _hour(hour_end_ms=200_000)
    result = r.decide_run(hour, [_item(0, 200_000, participants=_side())], head_ms=200_000,
                          finalize=True, mode="decide")  # fmt: skip
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    assert "guestStartTime" not in upsert["entity"]["metadata"]
    assert "guest_start_ms" not in result.hour["segments"][0]


# ---------------------------------------------------------------------------- 1.5.0 stories


ORIGIN_NS = 1_795_456_800_000_000_000
STORY_CLAIM = {
    "decision": "new", "story_key": "N1", "title": "Rates decision", "evidence": [],
    "evidence_note": "", "key_people": [{"name": "Dana"}], "key_organizations": [],
    "key_locations": [],
}  # fmt: skip


def _story_run(live: bool, mode: str = "decide", stories: Any = None):
    hour = _hour(hour_end_ms=200_000, origin_ns=ORIGIN_NS,
                 resolved={"person:dana": "p-dana"})  # fmt: skip
    items = [_item(0, 200_000, participants=[{"speaker_id": "H1", "side": "host"},
                                             {"speaker_id": "H2", "side": "guest",
                                              "name": "Dana"}],
                   story=STORY_CLAIM)]  # fmt: skip
    return r.decide_run(hour, items, head_ms=200_000, finalize=True, mode=mode,
                        now="2026-11-23T19:00:00Z", tenant_id="t-1", live_stories=live,
                        stories=stories)  # fmt: skip


def test_decide_without_live_stories_assigns_nothing():
    result = _story_run(False)
    assert result.stories is None and "story_lane" not in result.hour
    assert "story_assignment" not in result.hour["segments"][0]


def test_shadow_assigns_nothing_even_with_live_stories():
    assert _story_run(True, mode="shadow").stories is None


def test_decide_with_live_stories_assigns_the_settled_interview():
    result = _story_run(True)
    run = result.stories
    (story,) = run.doc["stories"].values()
    assert [p["seq"] for p in story["parts"]] == [1]
    assert result.hour["segments"][0]["story_assignment"]["key"] == "S1"
    assert run.doc["hours"]["hour-1"]["status"] == "final"
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    link = next(a for a in run.actions if a["kind"] == "set_links"
                and a["links"][0]["relationshipType"] == "part-of-story")  # fmt: skip
    # The part link waits for the interview's mint in the hour outbox.
    assert upsert["id"] in link["dependsOn"]
    assert all(a["id"].startswith("s") for a in run.actions)
    assert all(a["id"].startswith("a") for a in result.actions)


def test_a_close_assigns_the_segments_it_settles_from_their_stored_claims():
    hour = _hour(hour_end_ms=None, processed_until_ms=200_000, origin_ns=ORIGIN_NS,
                 resolved={"person:dana": "p-dana"},
                 segments=[{"seq": 1, "start_ms": 0, "end_ms": 200_000, "kind": "interview",
                            "status": "open", "held": 1, "ended_flag": False,
                            "participants": [{"speaker_id": "H1", "side": "host"},
                                             {"speaker_id": "H2", "side": "guest",
                                              "name": "Dana"}],
                            "story": STORY_CLAIM,
                            "entity": {"minted": False, "mint_key": None, "status": None}}],
                 next_seq=2)  # fmt: skip
    result = r.close_run(hour, reason="stalled", mode="decide", now="2026-11-23T19:00:00Z",
                         tenant_id="t-1", live_stories=True, stories=None)  # fmt: skip
    (story,) = result.stories.doc["stories"].values()
    assert story["parts"][0]["seq"] == 1 and story["title"] == "Rates decision"


def _open_story_doc() -> dict[str, Any]:
    """A source with one open story whose last part ended 40 min before this hour, and
    this hour recorded ``open`` by an earlier run (liveStories was on then)."""
    first_ns, last_ns = ORIGIN_NS - 3_000 * 10**9, ORIGIN_NS - 2_400 * 10**9
    story = {
        "key": "S1", "mint_key": "live-story:source-1:hour-0:1", "source_asset_id": "source-1",
        "status": "open", "closed_reason": None, "final_at": None, "title": "Rates decision",
        "summary": "", "summary_status": "pending", "summary_reason": None,
        "summary_part_count": 0, "first_start_ns": first_ns, "last_end_ns": last_ns,
        "last_activity_at": "2026-11-23T18:00:00Z",
        "key_entities": {"p-dana": {"type": "person", "name": "Dana", "parts": 1,
                                    "last_ns": last_ns}},
        "topics": {}, "linked_key_entities": [],
        "parts": [{"hour_asset_id": "hour-0", "seq": 1, "kind": "interview",
                   "entity_mint_key": "live-interview:hour-0:1", "name": "Rates decision",
                   "start_ms": 600_000, "end_ms": 1_200_000, "start_ns": first_ns,
                   "end_ns": last_ns, "guests": [], "summary": "", "excerpt": "",
                   "assigned_by": "new_story", "evidence": []}],
    }  # fmt: skip
    return {
        "schema": "live-source-stories/1", "source_asset_id": "source-1", "next_n": 2,
        "stories": {"S1": story},
        "hours": {"hour-1": {"origin_ns": ORIGIN_NS, "end_ms": 0, "settled_until_ms": 0,
                             "status": "open", "final_at": None,
                             "updated_at": "2026-11-23T18:55:00Z"}},
        "parts_index": {}, "tombstones": {}, "hosts": {},
        "outbox": {"seq": 0, "pending": [], "failed": []},
    }  # fmt: skip


def test_a_finalize_with_live_stories_off_still_records_the_hour_final_and_closes_idle():
    # Review B1: liveStories turned off while the hour was open.
    result = _story_run(False, stories=_open_story_doc())
    run = result.stories
    assert run is not None and run.changed is True
    assert run.doc["hours"]["hour-1"]["status"] == "final"
    # Nothing assigned: no new part, no assignment on the segment, no lane.
    assert "story_assignment" not in result.hour["segments"][0]
    assert [p["seq"] for p in run.doc["stories"]["S1"]["parts"]] == [1]
    assert "story_lane" not in result.hour
    # The analysed point passed the story's last part by the idle timeout: it goes final.
    assert run.doc["stories"]["S1"]["status"] == "final" and run.closed == ["S1"]
    assert any(a["kind"] == "summarize_story" and a["final"] is True for a in run.actions)


def test_a_close_with_live_stories_off_still_records_the_hour_final():
    hour = _hour(hour_end_ms=None, processed_until_ms=200_000, origin_ns=ORIGIN_NS,
                 segments=[], next_seq=1)  # fmt: skip
    result = r.close_run(hour, reason="stalled", mode="decide", now="2026-11-23T19:00:00Z",
                         tenant_id="t-1", live_stories=False,
                         stories=_open_story_doc())  # fmt: skip
    assert result.stories.doc["hours"]["hour-1"]["status"] == "final"


def test_live_stories_off_without_a_stories_document_reads_and_writes_nothing():
    assert _story_run(False, stories=None).stories is None
    # Shadow never records, either.
    assert _story_run(False, mode="shadow", stories=_open_story_doc()).stories is None


def test_acknowledge_reads_only_hour_ids_and_acknowledge_stories_only_story_ids():
    hour = _with_pending({"id": "a1", "kind": "upsert_interview"})
    after, _dead, _final = r.acknowledge(hour, ["a1", "s1", "p-1-2"], [], now="t")
    assert after["outbox"]["pending"] == []
    doc = {"schema": "live-source-stories/1", "source_asset_id": "source-1",
           "outbox": {"seq": 1, "pending": [{"id": "s1", "kind": "set_links", "storyKey": "S1"}],
                      "failed": []}}  # fmt: skip
    stories, _dead, _closed = r.acknowledge_stories(doc, ["a1", "p-1-2"], [], now="t")
    assert [a["id"] for a in stories["outbox"]["pending"]] == ["s1"]
    stories, _dead, _closed = r.acknowledge_stories(doc, ["s1"], [], now="t")
    assert stories["outbox"]["pending"] == []


# ---------------------------------------------------------------- 1.7.0


def _final_run(participants: list[dict[str, Any]], stories: Any = None, **hour: Any):
    return r.decide_run(
        _hour(hour_end_ms=200_000, **hour),
        [_item(0, 200_000, participants=participants, subject="Rates with Dana Rayes")],
        head_ms=200_000,
        finalize=True,
        mode="decide",
        cues=r.parse_cues(
            json.dumps(
                [
                    {"start_time": "00:00:01.000", "end_time": "00:00:05.000",
                     "speaker_id": "H1", "text": "Welcome."},
                    {"start_time": "00:00:06.000", "end_time": "00:00:09.000",
                     "speaker_id": "H2", "text": "Thanks."},
                ]
            )
        ),
        stories=stories,
    )  # fmt: skip


def test_a_host_only_interview_becomes_a_monologue():
    result = _final_run(
        [{"speaker_id": "H1", "side": "host"}, {"speaker_id": "H2", "side": "host"}]
    )
    (segment,) = result.hour["segments"]
    assert segment["kind"] == "monologue" and segment["no_guest"] is True
    assert not [a for a in result.actions if a["kind"] == "upsert_interview"]


def test_an_interview_with_a_guest_is_minted():
    result = _final_run(
        [{"speaker_id": "H1", "side": "host"}, {"speaker_id": "H2", "side": "guest"}]
    )
    assert [a["kind"] for a in result.actions][0] == "upsert_interview"


def test_the_interview_name_uses_the_resolved_persons_spelling_and_the_summary_has_cues():
    result = _final_run(
        [{"speaker_id": "H1", "side": "host"},
         {"speaker_id": "H2", "side": "guest", "name": "Dana Rayes"}],
        resolved={"person:dana rayes": "p-dana"},
        resolved_names={"p-dana": "DANA REYES"},
    )  # fmt: skip
    upsert = next(a for a in result.actions if a["kind"] == "upsert_interview")
    assert upsert["entity"]["name"] == "Rates with Dana Reyes"
    summary = next(a for a in result.actions if a["kind"] == "summarize_interview")
    assert summary["request"]["subject"] == "Rates with Dana Reyes"
    guest = next(p for p in summary["request"]["participants"] if p["speakerId"] == "H2")
    assert guest["name"] == "Dana Reyes" and guest["variants"] == ["Dana Rayes"]
    assert [c["text"] for c in summary["cues"]] == ["Welcome.", "Thanks."]


def test_a_deferred_final_keeps_the_hour_finalizing():
    hour = _hour(status="finalizing", outbox={"seq": 2, "pending": [{"id": "a1"}, {"id": "a2"}],
                                             "failed": []})  # fmt: skip
    state, moved, finalized = r.acknowledge(hour, ["a1"], [], now="t", defer_final=True)
    assert not finalized and state["status"] == "finalizing" and moved == []
    assert [a["id"] for a in state["outbox"]["pending"]] == ["a2"]
    state, moved, finalized = r.acknowledge(hour, ["a1", "a2"], [], now="t", defer_final=True)
    assert finalized and state["status"] == "final"
    _state, _moved, finalized = r.acknowledge(
        _hour(status="finalizing"), [], [], now="t", defer_final=True, other_pending=1
    )
    assert not finalized


def test_a_dead_lettered_summary_drops_its_embedded_cues():
    hour = _hour(outbox={"seq": 1, "pending": [{"id": "a1", "kind": "summarize_interview",
                                               "attempts": 2, "cues": [{"text": "x"}]}],
                         "failed": []})  # fmt: skip
    state, moved, _f = r.acknowledge(hour, [], [{"id": "a1", "status": 500}], now="t")
    assert "cues" not in moved[0] and "cues" not in state["outbox"]["failed"][0]


# ---------------------------------------------------------------- 1.7.1


def test_a_guest_the_recorded_hosts_list_is_still_interviewed():
    """1.7.1: one mislabel recorded Dana Rayes as a host of the source; the segment's own
    ``side: guest`` keeps the interview."""
    result = _final_run(
        [{"speaker_id": "H1", "side": "host"},
         {"speaker_id": "H2", "side": "guest", "name": "Dana Rayes"}],
        stories={"hosts": {"p-dana": "Dana Rayes"}},
        resolved={"person:dana rayes": "p-dana"},
    )  # fmt: skip
    (segment,) = result.hour["segments"]
    assert segment["kind"] == "interview" and not segment.get("no_guest")
    assert [a["kind"] for a in result.actions][0] == "upsert_interview"


# ---------------------------------------------------------------- 1.7.3

MIN = 60_000


def _cues(from_ms: int, to_ms: int, step: int = 30_000) -> list[dict[str, Any]]:
    return [
        {"start_ms": t, "end_ms": t + step, "speaker_id": f"w01_spk_{(t // step) % 2}",
         "text": f"words at {t}"}
        for t in range(from_ms, to_ms, step)
    ]  # fmt: skip


def _long_open(end_ms: int, **kw: Any) -> dict[str, Any]:
    participants = [
        {"speaker_id": "w01_spk_0", "name": "Ira Host", "side": "host"},
        {"speaker_id": "w01_spk_1", "name": "Dana Example", "side": "guest"},
    ]
    return _open(2, 1 * MIN, end_ms, held=5, participants=participants,
                 subject="Rates", topics=[{"category": "economy"}], guest_start_ms=95_000,
                 **kw)  # fmt: skip


def test_a_cut_tail_joins_its_first_part_back_to_the_open_segment():
    hour = _hour(segments=[_long_open(30 * MIN)], next_seq=3, settled_until_ms=MIN,
                 processed_until_ms=30 * MIN)  # fmt: skip
    items = [_item(21 * MIN, 31 * MIN, open_=True, subject="Rates and jobs",
                   participants=[{"speaker_id": "w01_spk_0", "side": "host"},
                                 {"speaker_id": "w01_spk_1", "side": "guest"}],
                   topics=[{"category": "labour"}])]  # fmt: skip
    result = r.decide_run(hour, items, head_ms=31 * MIN, finalize=False, mode="decide",
                          cues=_cues(21 * MIN, 31 * MIN), tail_cut_ms=21 * MIN)  # fmt: skip
    (segment,) = result.hour["segments"]
    assert (segment["seq"], segment["start_ms"], segment["end_ms"]) == (2, MIN, 31 * MIN)
    assert segment["held"] == 6 and segment["status"] == "open"
    assert segment["subject"] == "Rates and jobs"
    assert segment["guest_start_ms"] == 95_000
    assert [p.get("name") for p in segment["participants"]] == ["Ira Host", "Dana Example"]
    assert {t["category"] for t in segment["topics"]} == {"labour", "economy"}
    assert result.split == [] and result.retracted == []


def test_without_the_cut_the_same_partition_moves_the_start():
    hour = _hour(segments=[_long_open(30 * MIN)], next_seq=3, settled_until_ms=MIN,
                 processed_until_ms=30 * MIN)  # fmt: skip
    items = [_item(21 * MIN, 31 * MIN, open_=True)]
    result = r.decide_run(hour, items, head_ms=31 * MIN, finalize=False, mode="decide")
    assert result.hour["segments"][0]["start_ms"] == 21 * MIN


def test_a_cut_tail_that_starts_something_else_ends_the_segment_at_the_cut():
    hour = _hour(segments=[_long_open(30 * MIN)], next_seq=3, settled_until_ms=MIN,
                 processed_until_ms=30 * MIN)  # fmt: skip
    items = [_item(21 * MIN, 31 * MIN, "monologue", open_=True,
                   participants=[{"speaker_id": "w01_spk_0"}])]  # fmt: skip
    result = r.decide_run(hour, items, head_ms=31 * MIN, finalize=False, mode="decide",
                          tail_cut_ms=21 * MIN)  # fmt: skip
    first, second = result.hour["segments"]
    assert (first["seq"], first["start_ms"], first["end_ms"], first["kind"]) == (
        2, MIN, 21 * MIN, "interview")  # fmt: skip
    assert first["subject"] == "Rates" and first["guest_start_ms"] == 95_000
    assert (second["seq"], second["kind"]) == (3, "monologue")


def test_a_long_open_interview_keeps_its_opening_for_the_summary():
    # Uncut: the run sees the start and keeps the opening.
    hour = _hour(segments=[_long_open(20 * MIN)], next_seq=3, settled_until_ms=MIN,
                 processed_until_ms=20 * MIN)  # fmt: skip
    seen = r.decide_run(hour, [_item(MIN, 21 * MIN, open_=True)], head_ms=21 * MIN,
                        finalize=False, mode="decide", cues=_cues(MIN, 21 * MIN))  # fmt: skip
    head = seen.hour["segments"][0]["head_cues"]
    assert head[0]["start_ms"] == MIN and len(head) == 40
    # Cut: the opening is kept, and the settle's summary reads it with the cut tail.
    items = [_item(21 * MIN, 40 * MIN), _item(40 * MIN, 42 * MIN, "monologue", open_=True)]
    hour2 = copy.deepcopy(seen.hour)
    hour2["segments"][0]["held"] = 5
    cut = r.decide_run(hour2, items, head_ms=42 * MIN, finalize=True, mode="decide",
                       cues=_cues(21 * MIN, 42 * MIN), tail_cut_ms=21 * MIN)  # fmt: skip
    interview = cut.hour["segments"][0]
    assert interview["start_ms"] == MIN and "head_cues" not in interview
    (summary,) = [a for a in cut.actions if a["kind"] == "summarize_interview"]
    assert summary["cues"][0]["start_time"] == "00:01:00.000"
    assert summary["cues"][-1]["start_time"] == "00:39:30.000"


def test_a_short_interview_keeps_no_opening():
    hour = _hour(segments=[_open(2, MIN, 3 * MIN)], next_seq=3, settled_until_ms=MIN,
                 processed_until_ms=3 * MIN)  # fmt: skip
    result = r.decide_run(hour, [_item(MIN, 4 * MIN, open_=True)], head_ms=4 * MIN,
                          finalize=False, mode="decide", cues=_cues(MIN, 4 * MIN))  # fmt: skip
    assert "head_cues" not in result.hour["segments"][0]


# ------------------------------------------------- 1.7.5: one interview across a topic change


def _silver(first: list[dict[str, Any]], second: list[dict[str, Any]], gap_ms: int = 250):
    """Hour 01a2272d68c8 seq 7 and 8: one host and guest, split at a change of topic."""
    return [
        _item(214_152, 705_135, participants=first),
        _item(705_135 + gap_ms, 1_061_732, participants=second),
    ]


_HOST_GUEST = [
    {"speaker_id": "H2", "name": "Lisa Mateo"},
    {"speaker_id": "H5", "name": "Caleb Silver"},
]


def test_an_interview_split_at_a_change_of_topic_is_one_interview():
    parts = r.join_across_breaks(
        r.parse_partition(_silver(_HOST_GUEST, list(reversed(_HOST_GUEST))))
    )
    assert [(p.start_ms, p.end_ms) for p in parts] == [(214_152, 1_061_732)]
    # One continuous span: no parts or breaks are recorded.
    assert "parts" not in parts[0].fields and "breaks" not in parts[0].fields


def test_adjacent_interviews_with_another_guest_or_a_gap_stay_apart():
    other = [{"speaker_id": "H2", "name": "Lisa Mateo"}, {"speaker_id": "H9", "name": "Ann Lee"}]
    assert len(r.join_across_breaks(r.parse_partition(_silver(_HOST_GUEST, other)))) == 2
    late = _silver(_HOST_GUEST, _HOST_GUEST, gap_ms=r.BRIDGE_CONTIGUOUS_MS + 1_000)
    assert len(r.join_across_breaks(r.parse_partition(late))) == 2


def test_an_interview_after_a_joined_break_extends_its_last_part():
    items = [
        _item(0, 100_000, participants=_HOST_GUEST),
        _item(100_000, 160_000, "ad_break", participants=[]),
        _item(160_000, 200_000, participants=_HOST_GUEST),
        _item(200_000, 260_000, participants=_HOST_GUEST),
    ]
    (part,) = r.join_across_breaks(r.parse_partition(items))
    assert part.fields["parts"] == [
        {"start_ms": 0, "end_ms": 100_000},
        {"start_ms": 160_000, "end_ms": 260_000},
    ]
    assert part.fields["breaks"] == [{"start_ms": 100_000, "end_ms": 160_000}]


# ------------------------------------------- 1.8.1: one conversation, a host not yet heard


def _griffin(*speakers: str) -> list[dict[str, Any]]:
    """Hour 01a22dd45907 seq 24/25 (a test deployment): two hosts and one reporter as the guest."""
    people = {
        "H1": {"speaker_id": "H1", "name": "Tim Stannovec", "side": "host"},
        "H2": {"speaker_id": "H2", "name": "Ed Ludlow", "side": "host"},
        "H28": {"speaker_id": "H28", "name": "Matthew Griffin", "side": "guest"},
        "H9": {"speaker_id": "H9", "name": "Ann Lee", "side": "guest"},
    }
    return [dict(people[s]) for s in speakers]


def _griffin_items(second: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        _item(3_298_179, 3_417_788, participants=_griffin("H1", "H28", "H2")),
        _item(3_417_858, 3_480_000, participants=second, open_=True),
    ]


def test_a_continuation_with_a_host_not_yet_speaking_is_the_same_interview():
    parts = r.join_across_breaks(r.parse_partition(_griffin_items(_griffin("H1", "H28"))))
    assert [(p.start_ms, p.end_ms) for p in parts] == [(3_298_179, 3_480_000)]


def test_a_continuation_with_another_guest_voice_or_no_common_host_stays_apart():
    other_guest = _griffin("H1", "H2", "H9") + [
        {"speaker_id": "H10", "name": "Matthew Griffin", "side": "guest"}
    ]
    assert len(r.join_across_breaks(r.parse_partition(_griffin_items(other_guest)))) == 2
    guest_only = _griffin("H28") + [{"speaker_id": "H7", "name": "Kim Park", "side": "host"}]
    assert len(r.join_across_breaks(r.parse_partition(_griffin_items(guest_only)))) == 2


def test_an_interview_waits_while_the_next_one_with_its_guest_is_new():
    first = _open(24, 3_298_179, 3_417_788, held=3, participants=_griffin("H1", "H28", "H2"))
    second = _open(25, 3_417_858, 3_480_000, held=2, participants=_griffin("H1", "H28"))
    second["participants"][1]["name"] = None  # the card is not read yet
    k = 2
    assert r._waits_for_continuation([first, second], 0, k)
    second["held"] = 2 * k
    assert not r._waits_for_continuation([first, second], 0, k)
    # Another guest voice, a gap, or a monologue after it: no wait.
    other = _open(25, 3_417_858, 3_480_000, held=1, participants=_griffin("H1", "H9"))
    assert not r._waits_for_continuation([first, other], 0, k)
    late = _open(25, 3_417_788 + r.BRIDGE_CONTIGUOUS_MS + 1, 3_480_000, held=1,
                 participants=_griffin("H1", "H28"))  # fmt: skip
    assert not r._waits_for_continuation([first, late], 0, k)
    mono = _open(25, 3_417_858, 3_480_000, held=1, kind="monologue",
                 participants=_griffin("H28"))  # fmt: skip
    assert not r._waits_for_continuation([first, mono], 0, k)


def test_the_first_part_does_not_settle_before_the_continuation_can_join_it():
    hour = _hour(
        segments=[
            _open(24, 3_298_179, 3_417_788, held=2, participants=_griffin("H1", "H28", "H2")),
            _open(25, 3_417_858, 3_420_000, held=1, participants=_griffin("H1")),
        ],
        next_seq=26,
        settled_until_ms=3_298_179,
        processed_until_ms=3_420_000,
    )
    unnamed = _griffin("H1", "H28")
    unnamed[1]["name"] = None
    items = _griffin_items(unnamed)
    result = r.decide_run(hour, items, head_ms=3_480_000, finalize=False, mode="shadow")
    assert result.settled_now == []
    # The next run sees the guest named in the second part: one interview.
    named = _griffin_items(_griffin("H1", "H28"))
    named[1]["end_time"] = r.fmt_hms(3_540_000)
    result = r.decide_run(result.hour, named, head_ms=3_540_000, finalize=False, mode="shadow")
    spans = [(s["start_ms"], s["end_ms"]) for s in result.hour["segments"]]
    assert spans == [(3_298_179, 3_540_000)]


# ------------------------------------------- 1.8.1: an anchor hand-over is not an interview


def _simulcast() -> list[dict[str, Any]]:
    """Hour 01a22e0b39bf seq 23 (a test deployment): one named host, two speakers nothing names."""
    blank = {"name": None, "affiliation": None, "role": None, "side": "guest"}
    return [
        {"speaker_id": "H1", "name": "Romaine Bostick", "side": "host"},
        {"speaker_id": "H34", **blank},
        {"speaker_id": "H35", **blank},
    ]


def test_a_live_interview_without_an_identified_guest_settles_as_a_monologue_and_is_archived():
    minted = {"minted": True, "mint_key": "live-interview:hour-1:23", "status": "live"}
    segment = _open(23, 3_491_600, 3_600_000, participants=_simulcast(), entity=minted)
    hour = _hour(segments=[segment])
    assert r._reclassify_hostless(hour, [segment], {23}, None) == [23]
    assert segment["kind"] == "monologue" and segment["no_guest"] is True
    outbox = r._Outbox(hour)
    r._emit_actions(hour, outbox, [segment], {23}, [], [], {}, r.policy_of(hour), "complete")
    assert [a["kind"] for a in outbox.new] == ["archive_interview"]
    # A final interview is never reclassified.
    final = _open(23, 0, 60_000, participants=_simulcast(),
                  entity={**minted, "status": "final"})  # fmt: skip
    assert r._reclassify_hostless(hour, [final], {23}, None) == []
