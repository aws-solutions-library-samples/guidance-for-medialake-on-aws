"""interview-summary-live-prompt 1.0.0 (pipeline-state-live-entities).

The description of one finished live interview: two to four sentences for the interview's
page and one sentence per named participant for the person's page. The output contract
must refuse the placeholder answers a model writes when it does not plan ("N/A", one
short line, an empty participant summary), so the Models Service's repair retry runs.

1.0.1 is 1.0.0 with prompt caching off on every segment: one call per interview, and no
later call reads the cached prefix back.
"""

from __future__ import annotations

import re

import jsonschema
import pytest
import yaml

from tests.shipped_templates import resource_dir

PROMPT = "interview-summary-live-prompt"
SLOTS = (
    "transcript",
    "participants",
    "organizations",
    "topics",
    "locations",
    "subject",
    "start_time",
    "end_time",
)


def _body(version: str = "1.0.0") -> dict:
    return yaml.safe_load((resource_dir(PROMPT, version) / "body.yaml").read_text())


def _manifest(version: str = "1.0.0") -> dict:
    return yaml.safe_load((resource_dir(PROMPT, version) / "manifest.yaml").read_text())


def _schema() -> dict:
    return _body()["draft"]["outputContract"]["jsonSchema"]


def _templates() -> str:
    return "\n".join(s["templateBody"] for s in _body()["draft"]["segments"])


def _valid() -> dict:
    return {
        "description": (
            "Jane Doe, the finance minister, defended the new budget's spending cuts, saying "
            "the deficit would halve by 2027 without raising income tax. She argued that "
            "public sector pay rises of 3 percent were affordable because borrowing costs "
            "had fallen. She also announced a review of energy subsidies to report in March."
        ),
        "participants": [
            {
                "speaker_id": "H_2",
                "name": "Jane Doe",
                "summary": (
                    "Jane Doe, the finance minister, defended the budget's spending cuts and "
                    "said the deficit would halve by 2027."
                ),
            }
        ],
    }


def test_the_manifest_names_the_tenant_prompt_and_version() -> None:
    manifest = _manifest()
    assert manifest["kind"] == "StandaloneResource"
    assert manifest["metadata"]["name"] == "Interview Summary (Live)"
    assert manifest["metadata"]["category"] == "interview-extraction"
    assert manifest["spec"]["declared_version"] == "1.0.0"
    assert manifest["spec"]["source"]["repo_path"].endswith(f"{PROMPT}/1.0.0")


def test_every_slot_is_declared_and_referenced() -> None:
    slots = {s["name"]: s for s in _body()["draft"]["slots"]}
    assert set(slots) == set(SLOTS)
    assert slots["transcript"]["required"] is True
    assert all(slots[name]["required"] is False for name in SLOTS if name != "transcript")
    referenced = set(re.findall(r"\{\{(\w+)\}\}", _templates()))
    assert referenced == set(SLOTS)


def test_the_contract_sets_the_minimums_a_placeholder_fails() -> None:
    schema = _schema()
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["description", "participants"]
    description = schema["properties"]["description"]
    assert (description["minLength"], description["maxLength"]) == (200, 1200)
    participants = schema["properties"]["participants"]
    assert participants["maxItems"] == 10
    item = participants["items"]
    assert item["additionalProperties"] is False
    assert item["required"] == ["speaker_id", "name", "summary"]
    assert item["properties"]["speaker_id"]["minLength"] == 1
    assert item["properties"]["name"]["minLength"] == 2
    summary = item["properties"]["summary"]
    assert (summary["minLength"], summary["maxLength"]) == (60, 400)


def test_a_realistic_answer_passes() -> None:
    jsonschema.validate(_valid(), _schema())
    jsonschema.validate({**_valid(), "participants": []}, _schema())


@pytest.mark.parametrize(
    "answer",
    [
        {"description": "N/A", "participants": []},
        {"description": "The minister discussed the budget.", "participants": []},
        {
            **_valid(),
            "participants": [{"speaker_id": "H_2", "name": "Jane Doe", "summary": ""}],
        },
        {
            **_valid(),
            "participants": [{"speaker_id": "H_2", "name": "Jane Doe", "summary": "N/A"}],
        },
        {"description": _valid()["description"]},
        {**_valid(), "subject": "Budget"},
        {**_valid(), "participants": [{"speaker_id": "", "name": "Jane Doe", "summary": "x" * 80}]},
    ],
    ids=[
        "na",
        "one-short-sentence",
        "empty-summary",
        "na-summary",
        "no-participants-key",
        "extra-key",
        "blank-speaker",
    ],
)
def test_stub_answers_fail_the_contract(answer: dict) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer, _schema())


def test_the_rules_ask_for_substance_from_the_transcript_only() -> None:
    system = next(s for s in _body()["draft"]["segments"] if s["segmentId"] == "system")
    text = system["templateBody"]
    assert "TWO TO FOUR SENTENCES" in text
    assert "ONLY WHAT THE TRANSCRIPT SAYS" in text
    assert "ONE SENTENCE PER NAMED PARTICIPANT" in text
    assert "already been removed" in text  # ad breaks are cut out before the call


def test_1_0_1_caches_no_segment() -> None:
    segments = _body("1.0.0")["draft"]["segments"]
    assert segments
    assert all(segment["cacheable"] is False for segment in segments)
