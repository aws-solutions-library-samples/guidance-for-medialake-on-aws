"""Transcript-cues timelines: rules and answer schema generated from the contract."""

from __future__ import annotations

from typing import Any

import pytest
from domain.errors import OutputContractError
from domain.models import OutputContract, PromptContent, SegmentDefinition
from domain.renderer import render
from domain.segmentation import (
    VIDEO_PARTITION_RULE,
    apply_video_coverage,
    derive_transcript_json_schema,
    render_timelines,
)
from domain.validation import validate_output_contract

from .test_segment_binding import (
    USER,
    FakeFieldsGateway,
    _bound,
    _service,
    quiet_events,  # noqa: F401 - fixture
)


def _contract(**overrides: Any) -> OutputContract:
    data: dict[str, Any] = {
        "time_source": "transcript_cues",
        "segment_definitions": [
            {
                "name": "stories",
                "prompt": "One segment per story.",
                "coverage": "partition",
                "fields": {
                    "headline": {"type": "string", "description": "A short title."},
                    "storyType": {"type": "string", "enum": ["report", "live_shot"]},
                },
            },
            {
                "name": "interviews",
                "fields": {"people": {"type": "array", "items": {"type": "string"}}},
            },
        ],
    }
    data.update(overrides)
    return OutputContract.model_validate(data)


class TestRenderedRules:
    def test_every_timeline_gets_its_coverage_rule_and_fields(self):
        text = render_timelines(_contract())
        assert 'keys are "stories", "interviews"' in text
        assert "copied exactly from the start_time of a cue" in text
        stories, interviews = text.split("## stories")[1].split("## interviews")
        assert "Coverage: partition" in stories and "no gaps" in stories
        assert "One segment per story." in stories
        assert "- storyType (string, exactly one of: report, live_shot)" in stories
        assert "Coverage: sparse" in interviews and "empty list" in interviews
        assert "- people (list of string)" in interviews

    def test_the_schema_holds_cue_timecodes_and_the_fields(self):
        contract = _contract()
        schema = derive_transcript_json_schema(contract.segment_definitions)
        assert schema["required"] == ["stories", "interviews"]
        item = schema["properties"]["stories"]["items"]
        assert item["properties"]["start_time"]["type"] == "string"
        assert item["properties"]["metadata"]["properties"]["storyType"] == {
            "type": "string",
            "enum": ["report", "live_shot"],
        }
        assert item["additionalProperties"] is False


class TestContractShape:
    def test_valid_transcript_contract_needs_no_schema(self):
        validate_output_contract(_contract())

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"enforcement_mode": "segment_definition_array"}, "native_structured_output"),
            ({"pass_count": 2}, "passCount must be 1"),
            ({"segment_definitions": []}, "at least one segment definition"),
        ],
    )
    def test_refusals(self, overrides, message):
        with pytest.raises((OutputContractError, Exception), match=message):
            validate_output_contract(_contract(**overrides))

    def test_time_ranges_are_video_only(self):
        contract = _contract()
        contract.segment_definitions[0].time_ranges = [{"start": 0, "end": 10}]
        with pytest.raises(OutputContractError, match="timeRanges"):
            validate_output_contract(contract)

    def test_segment_definitions_still_refused_under_plain_structured_output(self):
        with pytest.raises(OutputContractError, match="only valid"):
            validate_output_contract(
                _contract(time_source="video_model", json_schema={"type": "object"})
            )


def test_render_closes_the_last_user_turn_with_the_timelines():
    content = PromptContent.model_validate(
        {
            "segments": [
                {"segment_id": "sys", "role": "system", "template_body": "You are an editor."},
                {"segment_id": "task", "role": "user", "template_body": "Transcript: {{t}}"},
            ],
            "slots": [{"name": "t", "type": "string"}],
            "output_contract": _contract().model_dump(mode="json"),
        }
    )
    ir = render(content, slot_values={"t": "[]"}).ir
    assert [m.role for m in ir.messages] == ["system", "user"]
    last = ir.messages[-1].parts[-1].text
    assert last.startswith("Timelines") and "## interviews" in last


def test_an_output_contract_segment_places_the_timelines():
    content = PromptContent.model_validate(
        {
            "segments": [
                {
                    "segment_id": "rules",
                    "content_type": "output_contract",
                    "template_body": "Return:",
                },
                {"segment_id": "task", "template_body": "Go."},
            ],
            "output_contract": _contract().model_dump(mode="json"),
        }
    )
    parts = [p.text for m in render(content).ir.messages for p in m.parts]
    assert parts[0].startswith("Return:\n\nTimelines")
    assert parts[-1] == "Go."


class TestPublish:
    def test_bound_transcript_definitions_expand_and_derive_the_schema(
        self,
        ddb_resource,
        quiet_events,  # noqa: F811
    ):
        service = _service(ddb_resource, FakeFieldsGateway())
        definition = _bound(coverage="partition").model_dump(mode="json")
        prompt_id = service.create_prompt(
            name="Transcript news",
            description="",
            tags=[],
            team_id=None,
            draft_content={
                "category": "completion",
                "segments": [{"segment_id": "task", "template_body": "Segment {{t}}"}],
                "slots": [{"name": "t", "type": "string"}],
                "output_contract": {
                    "time_source": "transcript_cues",
                    "segment_definitions": [definition],
                },
            },
            user_id=USER,
        ).prompt_id
        version = service.publish_version(prompt_id, "v1", USER)
        contract = version.output_contract
        assert contract.time_source == "transcript_cues"
        [expanded] = contract.segment_definitions
        assert expanded.coverage == "partition"
        assert list(expanded.fields) == ["headline", "storyType", "people"]
        story = contract.json_schema["properties"]["news_story"]["items"]
        assert story["properties"]["metadata"]["properties"]["storyType"]["enum"] == [
            "report",
            "live_shot",
        ]

        result = service.compile(prompt_id, alias=None, version=None, slot_values={"t": "[]"})
        text = result.ir.messages[-1].parts[-1].text
        assert "## news_story" in text and "Coverage: partition" in text
        assert "report = a pre-produced package" in text


def test_definitions_default_to_sparse():
    assert SegmentDefinition(name="x").coverage == "sparse"


class TestVideoCoverage:
    def _video(self) -> OutputContract:
        return OutputContract.model_validate(
            {
                "enforcement_mode": "segment_definition_array",
                "segment_definitions": [
                    {"name": "stories", "prompt": "One per story.", "coverage": "partition"},
                    {"name": "interviews", "prompt": "Only interviews."},
                ],
                "pass_count": 2,
            }
        )

    def test_partition_definitions_carry_the_generated_rule_once(self):
        once = apply_video_coverage(self._video())
        stories, interviews = once.segment_definitions
        assert stories.prompt == f"One per story. {VIDEO_PARTITION_RULE}"
        assert interviews.prompt == "Only interviews."  # sparse: Pegasus's default
        twice = apply_video_coverage(once)
        assert twice is once

    def test_transcript_contracts_are_untouched(self):
        contract = _contract()
        assert apply_video_coverage(contract) is contract


def test_transcript_timelines_need_no_video_segmentation_capability():
    from domain.validation import derive_capability_requirements

    content = PromptContent.model_validate(
        {
            "modality_io": {"input": ["text"], "output": ["timecoded_segments", "json"]},
            "segments": [{"segment_id": "task", "template_body": "Go."}],
            "output_contract": _contract().model_dump(mode="json"),
        }
    )
    assert derive_capability_requirements(content).needs_time_based_segmentation is False
    video = content.model_copy(
        update={
            "output_contract": content.output_contract.model_copy(
                update={"time_source": "video_model"}
            )
        }
    )
    assert derive_capability_requirements(video).needs_time_based_segmentation is True
