"""merge-onscreen-names 1.12.2 and 1.12.3: a clip played inside an interview is not a participant.

The partition prompt lists "every speaker_id with a cue in an interview segment ...
including the voice of a clip played inside it". On a news programme that made a
cruise-line chief, heard once in a 21 s soundbite at the top of a restaurant interview,
a participant of it; a card then named the nameless voice, and because diarization had
given the soundbite the speaker id of an analyst from an earlier interview, the graph
carried the analyst's voice under two people. The shape is reproduced here with
neutral names: the clip voice speaks one turn, a presenter plays it in and picks up
after it, and the guest's conversation goes on around it.
"""

from __future__ import annotations

import json
import logging

import handler as h
from node_middleware import NodeContext, NodeInput


def _ctx(config: dict) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="merge-onscreen-names",
        instance_id="n_merge01",
        version="1.12.3",
        config={"analysisPath": "", "segmentsPath": "items", "maxCardSpeakers": 0, **config},
        s3=None,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _ts(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{seconds % 60:06.3f}"


class _Programme:
    """Interview items built from turns; cues carry text so no name is unattested."""

    def __init__(self) -> None:
        self.cues: list[dict] = []
        self.items: list[dict] = []
        self.at = 0.0

    def interview(self, *turns: tuple[str, float], names: dict[str, str | None]) -> int:
        start = self.at
        for speaker, seconds in turns:
            self.cues.append(
                {
                    "start_time": _ts(self.at),
                    "end_time": _ts(self.at + seconds),
                    "speaker_id": speaker,
                    "text": " ".join(n for n in names.values() if n) + " said so.",
                }
            )
            self.at += seconds + 0.5
        self.items.append(
            {
                "kind": "interview",
                "start_time": _ts(start),
                "end_time": _ts(self.at - 0.5),
                "participants": [
                    {"name": name, "name_as_spoken": name, "speaker_id": speaker}
                    for speaker, name in names.items()
                ],
                "mentioned_people": [],
            }
        )
        self.at += 1.0
        return len(self.items) - 1


def _restaurant_programme() -> tuple[_Programme, int]:
    """Host S00. S02 is the analyst of the first interview and, by diarization, also the
    soundbite that opens the restaurant interview; S03 is the restaurant's guest."""
    p = _Programme()
    p.interview(
        ("S00", 30),
        ("S02", 60),
        ("S00", 20),
        ("S02", 70),
        names={"S00": "Ada Presenter", "S02": "Ben Analyst"},
    )
    # More interviews, so the analyst's id is not heard in most of them (a presenter).
    for guest, name in (("S04", "Cy Economist"), ("S06", "Ivy Strategist"), ("S07", "Kai Editor")):
        p.interview(
            ("S00", 25),
            (guest, 50),
            ("S00", 15),
            (guest, 40),
            names={"S00": "Ada Presenter", guest: name},
        )
    restaurant = p.interview(
        ("S02", 21),
        ("S05", 0.8),
        ("S00", 43),
        ("S03", 57),
        ("S00", 4),
        ("S03", 43),
        ("S00", 17),
        ("S03", 24),
        ("S00", 18),
        names={"S00": "Ada Presenter", "S03": "Dee Restaurateur", "S02": None},
    )
    return p, restaurant


def _run(p: _Programme, frames: list[dict], **config) -> dict:
    data = {"items": json.loads(json.dumps(p.items)), "frames": frames}
    full = {"frameTimeField": "time", "cues": json.dumps(p.cues), **config}
    return h.handler.__wrapped__(_ctx(full), NodeInput(data=data)).data


def _parts(out: dict, index: int) -> dict[str, str | None]:
    return {p["speaker_id"]: p.get("name") for p in out["items"][index]["participants"]}


def _card_on(p: _Programme, index: int, speaker: str, name: str) -> list[dict]:
    """Two card frames on the clip voice's turn inside item ``index``."""
    cue = next(
        c
        for c in p.cues
        if c["speaker_id"] == speaker
        and p.items[index]["start_time"] <= c["start_time"] <= p.items[index]["end_time"]
    )
    start = h._seconds(cue["start_time"])
    return [
        {
            "speaker_id": speaker,
            "time": start + offset,
            "analysis": {"nameCard": True, "name": name, "organization": "HARBOR CRUISES"},
        }
        for offset in (3.0, 6.0)
    ]


def test_the_soundbite_at_the_top_of_an_interview_is_not_its_participant() -> None:
    p, restaurant = _restaurant_programme()
    out = _run(p, _card_on(p, restaurant, "S02", "JORDAN VALE"))

    assert _parts(out, restaurant) == {"S00": "Ada Presenter", "S03": "Dee Restaurateur"}
    assert out["clip_voices"] == [
        {"item": restaurant, "speaker_id": "S02", "name": None, "turns": 1}
    ]
    assert out["merge_counts"]["clip_voices_withdrawn"] == 1
    # The card never names the analyst's voice as a second person.
    names_on_s02 = {
        part.get("name")
        for item in out["items"]
        for part in item["participants"]
        if part["speaker_id"] == "S02"
    }
    assert names_on_s02 == {"Ben Analyst"}


def test_a_named_clip_voice_becomes_a_mention() -> None:
    p, restaurant = _restaurant_programme()
    # Spoken ("That was Jordan Vale"), so the unattested-name pass keeps it.
    p.items[restaurant]["participants"][2].update(name="Jordan Vale", name_as_spoken="Jordan Vale")
    out = _run(p, [])

    assert "S02" not in _parts(out, restaurant)
    [mention] = [
        m for m in out["items"][restaurant]["mentioned_people"] if m["name"] == "Jordan Vale"
    ]
    assert (mention["moved_from"], mention["reason"]) == ("participants", "clip_voice")


def test_a_co_anchors_question_that_the_guest_answers_stays() -> None:
    """One turn, but the guest speaks either side of it: a participation."""
    p = _Programme()
    for _ in range(3):
        p.interview(("S00", 20), ("S09", 30), ("S00", 10), ("S09", 30), names={"S00": "Ada"})
    asked = p.interview(
        ("S00", 21),
        ("S04", 26),
        ("S01", 5.7),
        ("S04", 54),
        ("S00", 14),
        names={"S00": "Ada", "S04": "Eve Guest", "S01": "Fay Coanchor"},
    )
    out = _run(p, [])

    assert _parts(out, asked)["S01"] == "Fay Coanchor"
    assert out["clip_voices"] == []


def test_a_one_voice_report_and_a_guest_alone_with_the_host_stay() -> None:
    """With no conversation around the voice there is nothing it is played into."""
    p = _Programme()
    report = p.interview(("S07", 90), names={"S07": "Gil Correspondent"})
    alone = p.interview(("S00", 200), ("S08", 30), ("S00", 10), names={"S00": "Ada", "S08": "Hal"})
    out = _run(p, [])

    assert _parts(out, report) == {"S07": "Gil Correspondent"}
    assert _parts(out, alone)["S08"] == "Hal"


def _merged_guest_programme(clip_name: str) -> tuple[_Programme, int]:
    """1.12.3: S04 is a guest's voice in two earlier interviews. In the last one the host
    plays a soundbite that diarization put on S04, then talks with a guest whose answers
    it merged into the host's S00: no other voice holds a conversation there."""
    p = _Programme()
    p.interview(
        ("S00", 21), ("S04", 35), ("S00", 11), ("S04", 31), ("S00", 8), ("S04", 23),
        names={"S00": "Ada Presenter", "S04": "Ivy Strategist"},
    )  # fmt: skip
    p.interview(
        ("S00", 27), ("S04", 65), ("S00", 15), ("S04", 58),
        names={"S00": "Ada Presenter", "S04": "Lee Reporter"},
    )  # fmt: skip
    # More interviews, so S04 is not heard in most of them (a presenter).
    for guest, name in (("S05", "Cy Economist"), ("S06", "Kai Editor"), ("S07", "Ola Analyst")):
        p.interview(
            ("S00", 25), (guest, 50), ("S00", 15), (guest, 40),
            names={"S00": "Ada Presenter", guest: name},
        )  # fmt: skip
    clip = p.interview(
        ("S00", 21), ("S04", 31), ("S00", 187),
        names={"S00": "Ada Presenter", "S04": clip_name},
    )  # fmt: skip
    return p, clip


def test_a_clip_on_another_guests_voice_with_no_conversation_is_a_mention() -> None:
    p, clip = _merged_guest_programme("Uma Executive")
    out = _run(p, [])

    assert _parts(out, clip) == {"S00": "Ada Presenter"}
    assert {"item": clip, "speaker_id": "S04", "name": "Uma Executive", "turns": 1} in out[
        "clip_voices"
    ]
    [mention] = [m for m in out["items"][clip]["mentioned_people"] if m["name"] == "Uma Executive"]
    assert mention["reason"] == "clip_voice"
    # The guests who hold their conversations on S04 stay.
    assert _parts(out, 0)["S04"] == "Ivy Strategist"
    assert _parts(out, 1)["S04"] == "Lee Reporter"


def test_the_same_guest_back_for_one_turn_on_their_own_voice_stays() -> None:
    p, clip = _merged_guest_programme("Lee Reporter")
    out = _run(p, [])

    assert _parts(out, clip)["S04"] == "Lee Reporter"
    assert out["clip_voices"] == []


def test_zero_turns_gives_1_12_1s_output() -> None:
    p, restaurant = _restaurant_programme()
    out = _run(p, _card_on(p, restaurant, "S02", "JORDAN VALE"), clipVoiceMaxTurns=0)

    assert "S02" in _parts(out, restaurant)
    assert "clip_voices" not in out
    assert "clip_voices_withdrawn" not in out["merge_counts"]


def test_a_bad_setting_is_refused() -> None:
    import pytest

    p, _ = _restaurant_programme()
    for bad in (-1, 1.5, True, "1"):
        with pytest.raises(ValueError, match="clipVoiceMaxTurns"):
            _run(p, [], clipVoiceMaxTurns=bad)
