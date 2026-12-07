"""dialogue-interview-extraction-live-prompt 3.0.0.

The partition call now says, per segment, which story it belongs to: a required ``story``
claim (continues / new / none, with evidence and key entities, every key required and nulls
for ``none``) and a required ``side`` per participant. The source's open stories arrive in a
new ``open_stories`` slot in the uncached task segment, so the cached system segment stays
2.0.0's byte for byte apart from the appended story rules.
"""

from __future__ import annotations

import re

import jsonschema
import pytest
import yaml

from tests.shipped_templates import resource_dir

LIVE = "dialogue-interview-extraction-live-prompt"

#: The block 3.0.0 adds to the system segment, from its heading to the closing instruction.
_RULES_HEADING = "STORIES — WHICH STORY EACH SEGMENT BELONGS TO"
_CLOSING = "Return STRICTLY valid JSON, with no commentary, preamble or code fence."


def _load(version: str = "1.0.0") -> dict:
    return yaml.safe_load((resource_dir(LIVE, version) / "body.yaml").read_text())


def _manifest(version: str = "1.0.0") -> dict:
    return yaml.safe_load((resource_dir(LIVE, version) / "manifest.yaml").read_text())


def _schema(version: str = "1.0.0") -> dict:
    return _load(version)["draft"]["outputContract"]["jsonSchema"]


def _segments(version: str = "1.0.0") -> dict[str, dict]:
    return {s["segmentId"]: s for s in _load(version)["draft"]["segments"]}


def _story(**overrides: object) -> dict:
    return {
        "decision": "new",
        "story_key": "N1",
        "title": "Nvidia reinstates its chief executive",
        "evidence": [],
        "evidence_note": "",
        "key_people": [{"name": "Jensen Huang"}],
        "key_organizations": [{"name": "Nvidia"}],
        "key_locations": [],
        **overrides,
    }


_NONE = {
    "decision": "none",
    "story_key": None,
    "title": None,
    "evidence": [],
    "evidence_note": "",
    "key_people": [],
    "key_organizations": [],
    "key_locations": [],
}


def _participant(speaker_id: str, name: str, side: str) -> dict:
    return {
        "name_as_spoken": name,
        "name_evidence_sentence_id": 3,
        "name": name,
        "name_spelling_corrected": False,
        "speaker_id": speaker_id,
        "role": None,
        "affiliation": None,
        "side": side,
    }


def _segment(**overrides: object) -> dict:
    return {
        "start_time": "00:02:42.120",
        "end_time": "00:05:51.300",
        "subject": "Nvidia board turmoil",
        "kind": "interview",
        "boundary_reason": "Turn to the Nvidia board",
        "participants": [
            _participant("SPEAKER_01", "Alex Rivera", "host"),
            _participant("SPEAKER_04", "Jordan Lee", "guest"),
        ],
        "mentioned_people": [],
        "topics": [],
        "locations": [],
        "open": False,
        "resumes_interview": False,
        "story": _story(),
        **overrides,
    }


def _recorded_answer() -> dict:
    """The shape the reference hour's partition takes with stories: a frame, a new story, an
    ad break, a monologue returning to it and an interview continuing an open story."""
    return {
        "segments": [
            _segment(
                start_time="00:00:00.000",
                end_time="00:02:42.000",
                kind="programme_frame",
                subject="Opening headlines",
                boundary_reason="The programme opens",
                participants=[],
                story=_NONE,
            ),
            _segment(),
            _segment(
                start_time="00:05:51.400",
                end_time="00:08:10.000",
                kind="ad_break",
                subject="Advertisements",
                boundary_reason="Break for advertisements",
                participants=[],
                story=_NONE,
            ),
            _segment(
                start_time="00:08:10.100",
                end_time="00:09:40.000",
                kind="monologue",
                subject="Nvidia board update",
                boundary_reason="Back to the Nvidia board",
                participants=[],
                story=_story(
                    decision="continues",
                    evidence=["anchor_return", "same_key_entities"],
                    evidence_note="The anchor returns to the board vote.",
                ),
            ),
            _segment(
                start_time="00:09:40.100",
                end_time="00:14:00.000",
                story=_story(
                    decision="continues",
                    story_key="S3",
                    title="Chip export rules",
                    evidence=["same_subject"],
                    key_people=[],
                    key_organizations=[{"name": "Commerce Department"}],
                ),
            ),
        ]
    }


# --------------------------------------------------------------------------- the manifest


# --------------------------------------------------------------------------- the contract


def test_a_recorded_answer_with_stories_passes() -> None:
    jsonschema.validate(_recorded_answer(), _schema())


def test_every_segment_carries_a_story_claim() -> None:
    answer = _recorded_answer()
    del answer["segments"][1]["story"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer, _schema())


@pytest.mark.parametrize(
    "key",
    [
        "decision",
        "story_key",
        "title",
        "evidence",
        "evidence_note",
        "key_people",
        "key_organizations",
        "key_locations",
    ],
)
def test_every_story_key_is_required(key: str) -> None:
    story = _story()
    del story[key]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [_segment(story=story)]}, _schema())


@pytest.mark.parametrize(
    "story",
    [
        _story(decision="maybe"),
        _story(story_key="story-1"),
        _story(story_key="X1"),
        _story(title="ab"),
        _story(title="x" * 121),
        _story(evidence=["same_vibe"]),
        _story(evidence=["same_event"] * 5),
        _story(evidence_note="x" * 301),
        _story(key_people=[{"name": f"P{i}"} for i in range(7)]),
        _story(key_organizations=[{"name": f"O{i}"} for i in range(7)]),
        _story(key_locations=[{"name": f"L{i}"} for i in range(5)]),
        _story(key_people=[{"name": "Jensen Huang", "role": "CEO"}]),
        _story(extra=True),
    ],
    ids=[
        "unknown-decision",
        "free-key",
        "wrong-prefix",
        "short-title",
        "long-title",
        "unknown-evidence",
        "too-much-evidence",
        "long-note",
        "seven-people",
        "seven-organizations",
        "five-locations",
        "extra-person-key",
        "extra-story-key",
    ],
)
def test_a_malformed_claim_fails(story: dict) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [_segment(story=story)]}, _schema())


def test_none_takes_nulls() -> None:
    jsonschema.validate({"segments": [_segment(story=_NONE)]}, _schema())


def test_every_participant_has_a_side() -> None:
    segment = _segment()
    del segment["participants"][1]["side"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [segment]}, _schema())
    segment["participants"][1]["side"] = "interviewee"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [segment]}, _schema())


# --------------------------------------------------------------------------- the segments


def test_open_stories_is_a_slot_in_the_uncached_task_segment() -> None:
    slots = {s["name"]: s for s in _load()["draft"]["slots"]}
    assert slots["open_stories"]["required"] is False
    segments = _segments()
    assert segments["task"]["cacheable"] is False
    assert "{{open_stories}}" in segments["task"]["templateBody"]
    assert "{{open_stories}}" not in segments["system"]["templateBody"]
    # Next to the settled segments, the other per-call fact.
    task = segments["task"]["templateBody"]
    assert task.index("{{settled_segments}}") < task.index("{{open_stories}}")
    assert task.index("{{open_stories}}") < task.index("{{hour_speakers}}")


def test_every_slot_is_declared_and_referenced() -> None:
    declared = {s["name"] for s in _load()["draft"]["slots"]}
    referenced = set(
        re.findall(r"\{\{(\w+)\}\}", "\n".join(s["templateBody"] for s in _segments().values()))
    )
    assert referenced == declared
    assert declared == {s["name"] for s in _load("1.0.0")["draft"]["slots"]} | {"open_stories"}


def test_the_story_rules_say_the_four_things() -> None:
    rules = _segments()["system"]["templateBody"]
    rules = rules[rules.index(_RULES_HEADING) : rules.index(_CLOSING)]
    assert "Continue only a story listed in open_stories or introduced earlier" in rules
    assert "prefer new" in rules
    assert "anchor_return" in rules
    assert "hosts are never key people" in rules


def test_the_other_segments_are_unchanged() -> None:
    assert _segments()["shape"] == _segments("1.0.0")["shape"]
