"""The dialogue extraction contract refuses a placeholder answer.

On 7 of 31 news programmes in dev, Claude Sonnet 5.5 answered dialogue-interview-extraction
1.2.0 with one segment whose start_time, end_time, subject and boundary_reason were all "x"
(about 105 output tokens for a 20-minute transcript). The schema asked for minLength 1, so
the Models Service's contract check accepted it, normalize-partition filled the whole
programme with that one segment, and the programme lost every interview. The service gives a
violating object one repair retry, so the contract must make the placeholder a violation.
The Models Service checks minLength/maxLength and skips pattern, which is why the lengths
carry the check. The times also carry the hh:mm:ss.sss pattern, so a validator that does
read it refuses a malformed time too.
"""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[3]
_BODY = (
    _ROOT
    / "extensions/templates/resources/prompts/dialogue-interview-extraction-prompt/1.0.0/body.yaml"
)


def _schema() -> dict:
    body = yaml.safe_load(_BODY.read_text())
    contract = body["draft"]["outputContract"]
    return contract.get("schema") or contract["jsonSchema"]


def _segment(**overrides: object) -> dict:
    segment = {
        "start_time": "00:00:15.373",
        "end_time": "00:00:55.758",
        "subject": "Opening headlines",
        "kind": "programme_frame",
        "boundary_reason": "Programme opening and headlines",
        "participants": [],
        "mentioned_people": [],
        "mentioned_organizations": [],
        "topics": [],
        "locations": [],
    }
    segment.update(overrides)
    return segment


def test_a_real_segment_conforms() -> None:
    jsonschema.validate({"segments": [_segment()]}, _schema())


def test_the_placeholder_answer_seen_live_is_a_violation() -> None:
    placeholder = _segment(start_time="x", end_time="x", subject="x", boundary_reason="x")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [placeholder]}, _schema())


@pytest.mark.parametrize("field", ["start_time", "end_time", "subject", "boundary_reason"])
def test_each_placeholder_field_alone_is_a_violation(field: str) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"segments": [_segment(**{field: "x"})]}, _schema())


def test_the_check_uses_lengths_the_models_service_enforces() -> None:
    props = _schema()["properties"]["segments"]["items"]["properties"]
    for field in ("start_time", "end_time"):
        assert props[field]["minLength"] >= 8
    for field in ("subject", "boundary_reason"):
        assert props[field]["minLength"] >= 3
