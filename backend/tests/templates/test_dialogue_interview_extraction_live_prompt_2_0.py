"""dialogue-interview-extraction-live-prompt 2.0.0 (pipeline-state-live-entities).

One interviewer with one guest is one interview, a different guest or interviewer starts a
new one, and an ad break inside an interview is its own ``ad_break`` segment that does not
end it (``resumes_interview`` on the part after the break). The contract is 1.0.0's plus
that kind and that field.
"""

from __future__ import annotations

import jsonschema
import pytest
import yaml

from tests.shipped_templates import resource_dir

LIVE = "dialogue-interview-extraction-live-prompt"


def _load(version: str) -> dict:
    return yaml.safe_load((resource_dir(LIVE, version) / "body.yaml").read_text())


def _schema(version: str = "1.0.0") -> dict:
    return _load(version)["draft"]["outputContract"]["jsonSchema"]


def _system(version: str = "1.0.0") -> str:
    segments = _load(version)["draft"]["segments"]
    return next(s for s in segments if s["segmentId"] == "system")["templateBody"]


def _segment(**overrides: object) -> dict:
    return {
        "start_time": "00:01:31.002",
        "end_time": "00:05:34.553",
        "subject": "Summit in the capital",
        "kind": "interview",
        "boundary_reason": "Turn to the summit",
        "participants": [],
        "mentioned_people": [],
        "topics": [],
        "locations": [],
        "open": False,
        "resumes_interview": False,
        **overrides,
    }


def test_every_segment_says_whether_it_resumes_an_interview() -> None:
    segment = _segment()
    del segment["resumes_interview"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [segment]}, _schema())


def test_the_rules_name_the_guest_change_and_the_break() -> None:
    system = _system()
    assert "A DIFFERENT INTERVIEW" in system
    assert "ad_break" in system and "resumes_interview" in system
    assert "An ad break inside an interview does not end the interview" in system
    # 1.0.0's rule that a second guest is the same subject is narrowed, not kept.
    assert "A second guest brought into the same discussion is the same subject." not in system
