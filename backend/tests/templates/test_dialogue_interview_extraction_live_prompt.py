"""dialogue-interview-extraction-live-prompt 1.0.0 (pipeline-state-live-entities).

The shared partition prompt's rules for the tail of a live hour. The rules are a copy, and a
copy drifts, so the shared prompt's system text must survive in the live one; and the output
contract must refuse the live-hour placeholder (one segment with "x" in every field) that the
shared contract's ``minLength: 1`` let through.
"""

from __future__ import annotations

import jsonschema
import pytest
import yaml

from tests.shipped_templates import resource_dir

LIVE = "dialogue-interview-extraction-live-prompt"
SHARED = "dialogue-interview-extraction-prompt"


def _load(resource: str, name: str) -> dict:
    return yaml.safe_load((resource_dir(resource, "1.0.0") / name).read_text())


def _segment(segment_id: str, body: dict) -> dict:
    return next(s for s in body["draft"]["segments"] if s["segmentId"] == segment_id)


def _schema() -> dict:
    return _load(LIVE, "body.yaml")["draft"]["outputContract"]["jsonSchema"]


def _answer_segment(**overrides: object) -> dict:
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
        **overrides,
    }


def test_the_tenant_prompt_name_differs_from_the_shared_prompt() -> None:
    live = _load(LIVE, "manifest.yaml")["metadata"]
    shared = _load(SHARED, "manifest.yaml")["metadata"]
    assert live["name"] == "Dialogue Interview Extraction (Live)"
    assert live["name"] != shared["name"]
    assert live["kind"] == "prompt"


@pytest.mark.parametrize(
    "overrides",
    [
        {"start_time": "x", "end_time": "x", "subject": "x", "boundary_reason": "x"},
        {"start_time": "x"},
        {"end_time": "0:05:34.553"},
        {"subject": "x"},
        {"boundary_reason": "x"},
    ],
)
def test_the_placeholder_fails_the_contract(overrides: dict) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [_answer_segment(**overrides)]}, _schema())


def test_every_segment_says_whether_it_is_open() -> None:
    segment = _answer_segment()
    del segment["open"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [segment]}, _schema())
