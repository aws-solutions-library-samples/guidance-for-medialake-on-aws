"""interview-summary-titled-live-prompt 1.0.0.

interview-summary-live-prompt 1.0.1 with a title that covers the whole interview. The
partition named a live interview from the tail one run read, so a long interview was named
after its last minutes; summarize-live-interview 1.3.0 reads this title and renames the
interview. Every segment stays uncached, and the contract still refuses a placeholder.
"""

from __future__ import annotations

import re

import jsonschema
import pytest
import yaml

from tests.shipped_templates import resource_dir

PROMPT = "interview-summary-titled-live-prompt"
BASE = "interview-summary-live-prompt"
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


def _body(prompt: str = PROMPT, version: str = "1.0.0") -> dict:
    return yaml.safe_load((resource_dir(prompt, version) / "body.yaml").read_text())


def _manifest() -> dict:
    return yaml.safe_load((resource_dir(PROMPT, "1.0.0") / "manifest.yaml").read_text())


def _schema() -> dict:
    return _body()["draft"]["outputContract"]["jsonSchema"]


def _templates() -> str:
    return "\n".join(s["templateBody"] for s in _body()["draft"]["segments"])


_VALID = {
    "title": "Jane Doe on the budget, public sector pay and energy subsidies",
    "description": (
        "Jane Doe, the finance minister, defended the new budget's spending cuts, saying the "
        "deficit would halve by 2027 without raising income tax. She argued that public sector "
        "pay rises of 3 percent were affordable because borrowing costs had fallen."
    ),
    "participants": [
        {
            "speaker_id": "H_2",
            "name": "Jane Doe",
            "summary": "Jane Doe, the finance minister, defended the budget's spending cuts "
            "and said the deficit would halve by 2027.",
        }
    ],
}


def test_the_manifest_names_its_own_tenant_prompt() -> None:
    manifest = _manifest()
    assert manifest["kind"] == "StandaloneResource"
    assert manifest["metadata"]["standalone_resource_id"] == PROMPT
    assert manifest["metadata"]["name"] == "Interview Summary And Title (Live)"
    assert manifest["metadata"]["kind"] == "prompt"
    assert manifest["spec"]["declared_version"] == "1.0.0"
    assert manifest["spec"]["source"]["repo_path"].endswith(f"{PROMPT}/1.0.0")


def test_the_slots_are_the_untitled_prompt_s() -> None:
    slots = {s["name"] for s in _body()["draft"]["slots"]}
    assert slots == set(SLOTS) == {s["name"] for s in _body(BASE, "1.0.0")["draft"]["slots"]}
    assert set(re.findall(r"\{\{(\w+)\}\}", _templates())) == set(SLOTS)


def test_no_segment_is_cached() -> None:
    assert all(s["cacheable"] is False for s in _body()["draft"]["segments"])


def test_the_contract_adds_a_bounded_title() -> None:
    schema = _schema()
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["description", "title", "participants"]
    title = schema["properties"]["title"]
    assert (title["minLength"], title["maxLength"]) == (10, 120)
    base = _body(BASE, "1.0.0")["draft"]["outputContract"]["jsonSchema"]["properties"]
    assert schema["properties"]["description"] == base["description"]
    assert schema["properties"]["participants"] == base["participants"]


def test_a_realistic_answer_passes() -> None:
    jsonschema.validate(_VALID, _schema())


@pytest.mark.parametrize(
    "answer",
    [
        {k: v for k, v in _VALID.items() if k != "title"},
        {**_VALID, "title": "Budget"},
        {**_VALID, "title": "x" * 121},
        {**_VALID, "description": "N/A"},
        {**_VALID, "extra": 1},
    ],
    ids=["no-title", "short-title", "long-title", "placeholder", "extra-key"],
)
def test_stub_answers_fail_the_contract(answer: dict) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer, _schema())


def test_the_rules_ask_for_a_title_of_the_whole_interview() -> None:
    system = next(s for s in _body()["draft"]["segments"] if s["segmentId"] == "system")
    text = system["templateBody"]
    assert "THE TITLE: THE WHOLE INTERVIEW IN A FEW WORDS" in text
    assert "never five or more" in text
    assert "PLACEHOLDER IS REJECTED" in text
