"""story-summary-live-prompt 1.0.0.

The summary of one live story across its parts: two to five sentences for the story's page.
The output contract must refuse a placeholder ("N/A", one short line) so the Models
Service's repair retry runs, and every segment is uncached, as interview-summary-live-prompt
1.0.1: one call per story change, and no later call reads a cached prefix back.
"""

from __future__ import annotations

import re

import jsonschema
import pytest
import yaml

from tests.shipped_templates import resource_dir

PROMPT = "story-summary-live-prompt"
SLOTS = ("title", "parts", "key_entities")


def _body() -> dict:
    return yaml.safe_load((resource_dir(PROMPT, "1.0.0") / "body.yaml").read_text())


def _manifest() -> dict:
    return yaml.safe_load((resource_dir(PROMPT, "1.0.0") / "manifest.yaml").read_text())


def _schema() -> dict:
    return _body()["draft"]["outputContract"]["jsonSchema"]


def _templates() -> str:
    return "\n".join(s["templateBody"] for s in _body()["draft"]["segments"])


_VALID = {
    "summary": (
        "Nvidia's board reinstated Jensen Huang as chief executive after a weekend of "
        "turmoil. Analysts interviewed across the hour said investors had pressed for his "
        "return, and a correspondent reported the board would be reshaped."
    )
}


def test_the_manifest_names_the_tenant_prompt_and_version() -> None:
    manifest = _manifest()
    assert manifest["kind"] == "StandaloneResource"
    assert manifest["metadata"]["standalone_resource_id"] == PROMPT
    assert manifest["metadata"]["name"] == "Story Summary (Live)"
    assert manifest["metadata"]["kind"] == "prompt"
    assert manifest["spec"]["declared_version"] == "1.0.0"
    assert manifest["spec"]["source"]["repo_path"].endswith(f"{PROMPT}/1.0.0")


def test_every_slot_is_declared_and_referenced() -> None:
    slots = {s["name"]: s for s in _body()["draft"]["slots"]}
    assert set(slots) == set(SLOTS)
    assert slots["title"]["required"] is True
    assert slots["parts"]["required"] is True
    assert slots["key_entities"]["required"] is False
    assert set(re.findall(r"\{\{(\w+)\}\}", _templates())) == set(SLOTS)


def test_no_segment_is_cached() -> None:
    segments = _body()["draft"]["segments"]
    assert {s["segmentId"] for s in segments} == {"system", "task", "shape"}
    assert all(segment["cacheable"] is False for segment in segments)


def test_the_contract_is_one_bounded_summary() -> None:
    schema = _schema()
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["summary"]
    summary = schema["properties"]["summary"]
    assert (summary["minLength"], summary["maxLength"]) == (80, 1200)


def test_a_realistic_answer_passes() -> None:
    jsonschema.validate(_VALID, _schema())


@pytest.mark.parametrize(
    "answer",
    [
        {"summary": "N/A"},
        {"summary": "Nvidia story."},
        {},
        {**_VALID, "title": "Nvidia"},
        {"summary": "x" * 1201},
    ],
    ids=["na", "one-short-line", "empty", "extra-key", "too-long"],
)
def test_stub_answers_fail_the_contract(answer: dict) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer, _schema())


def test_the_rules_ask_for_substance_from_the_parts_only() -> None:
    system = next(s for s in _body()["draft"]["segments"] if s["segmentId"] == "system")
    text = system["templateBody"]
    assert "TWO TO FIVE SENTENCES" in text
    assert "ONLY WHAT THE PARTS SAY" in text
    assert "PLACEHOLDER IS REJECTED" in text
