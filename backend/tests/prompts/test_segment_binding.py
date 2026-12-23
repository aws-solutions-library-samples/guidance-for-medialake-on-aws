"""Schema-bound definitions and the transcript method."""

from __future__ import annotations

import pytest
from domain.errors import OutputContractError, SegmentDefinitionError
from domain.models import Definition, PromptContent
from domain.segment_binding import derive_segment_json_schema, expand_bound_definition, is_bound
from domain.segmentation import (
    VIDEO_PARTITION_RULE,
    apply_video_coverage,
    derive_transcript_json_schema,
    render_timelines,
)

from ._harness import TEST_USER_ID, make_service

BLOCK_FIELDS = [
    {"name": "headline", "type": "string", "description": "Headline"},
    {"name": "tone", "type": "enum", "enum": ["calm", "urgent"], "description": "Tone"},
    {"name": "topics", "type": "array", "itemType": "string", "description": "Topics"},
    {"name": "geo", "type": "bbox", "description": "Where"},
]


def bound(**guidance) -> Definition:
    return Definition(
        id="story",
        schema_binding={"namespace": "editorial.stories"},
        field_guidance=guidance or {"headline": "One line."},
    )


class TestExpand:
    def test_fields_come_from_the_block_in_guidance_order(self):
        d = expand_bound_definition(
            bound(
                tone={"description": "Mood", "values": {"calm": "steady", "urgent": "breaking"}},
                headline="One line",
            ),
            block_id="blk",
            major=2,
            block_fields=BLOCK_FIELDS,
        )
        assert list(d.fields) == ["tone", "headline"]
        assert (
            d.fields["tone"]["enum"] == ["calm", "urgent"]
            and "urgent = breaking" in d.fields["tone"]["description"]
        )
        assert d.schema_binding.block_id == "blk" and d.schema_binding.major == 2
        assert is_bound(d)

    @pytest.mark.parametrize(
        ("guidance", "match"),
        [
            ({"nope": "x"}, "not a field"),
            ({"geo": "x"}, "cannot fill"),
            ({"tone": {"description": "m", "values": {"calm": "s"}}}, "gives no meaning"),
            (
                {
                    "tone": {
                        "description": "m",
                        "values": {"calm": "s", "urgent": "u", "extra": "e"},
                    }
                },
                "does not admit",
            ),
            ({"headline": {"description": "m", "values": {"x": "y"}}}, "no vocabulary"),
        ],
    )
    def test_problems_are_named(self, guidance, match):
        with pytest.raises(SegmentDefinitionError, match=match):
            expand_bound_definition(
                bound(**guidance), block_id="b", major=1, block_fields=BLOCK_FIELDS
            )

    def test_derived_answer_schema(self):
        d = Definition(
            id="d", fields=[{"name": "a", "type": "string", "description": "x", "enum": ["p"]}]
        )
        schema = derive_segment_json_schema([d])
        assert schema["properties"]["d"]["items"]["properties"]["metadata"]["properties"]["a"] == {
            "type": "string",
            "enum": ["p"],
        }


class TestTranscript:
    def test_rules_and_schema_from_the_same_definitions(self):
        defs = [
            Definition(
                id="story",
                coverage="partition",
                fields=[{"name": "h", "type": "string", "description": "H"}],
            )
        ]
        text = render_timelines(defs)
        assert "## story" in text and "Coverage: partition" in text and "- h (string): H" in text
        schema = derive_transcript_json_schema(defs)
        assert schema["required"] == ["story"]
        assert (
            schema["properties"]["story"]["items"]["properties"]["start_time"]["type"] == "string"
        )

    def test_video_partition_rule_is_appended_once(self):
        content = PromptContent(
            prompt_type="segmentation",
            definitions=[
                Definition(
                    id="d",
                    coverage="partition",
                    description="Stories.",
                    fields=[{"name": "a", "type": "string", "description": "x"}],
                )
            ],
        )
        once = apply_video_coverage(content)
        assert once.definitions[0].description.endswith(VIDEO_PARTITION_RULE)
        assert apply_video_coverage(once) is once
        transcript = content.model_copy(update={"time_source": "transcript_cues"})
        assert apply_video_coverage(transcript) is transcript


class TestServiceExpansion:
    def test_publish_pins_the_block_and_compile_sends_the_definitions(self, ddb_resource):
        service = make_service(ddb_resource)
        pid = service.create_prompt(
            name="Seg",
            description="",
            tags=[],
            team_id=None,
            user_id=TEST_USER_ID,
            prompt_type="segmentation",
            draft_content={
                "definitions": [
                    bound(
                        headline="One line",
                        tone={"description": "m", "values": {"calm": "s", "urgent": "u"}},
                    ).model_dump()
                ]
            },
        ).prompt_id
        version = service.publish_version(pid, TEST_USER_ID)
        definition = version.definitions[0]
        assert (
            definition.schema_binding.block_id == "blk-editorial.stories"
            and definition.schema_binding.major == 3
        )
        assert list(definition.fields) == ["headline", "tone"]
        result = service.compile(pid, values={})
        assert result.segmentation is not None and result.segmentation.definitions[0].fields[
            "tone"
        ]["enum"] == ["calm", "urgent"]
        assert result.output.resolved_schema["properties"]["story"] and result.needs.pass_count == 1
        assert result.ir.messages == []

    def test_without_the_schema_service_publish_fails_closed(self, ddb_resource):
        service = make_service(ddb_resource, schema_gateway=None)
        pid = service.create_prompt(
            name="Seg",
            description="",
            tags=[],
            team_id=None,
            user_id=TEST_USER_ID,
            prompt_type="segmentation",
            draft_content={"definitions": [bound().model_dump()]},
        ).prompt_id
        with pytest.raises(OutputContractError):
            service.publish_version(pid, TEST_USER_ID)

    def test_transcript_prompt_compiles_instructions_plus_rules(self, ddb_resource):
        service = make_service(ddb_resource)
        pid = service.create_prompt(
            name="Transcript",
            description="",
            tags=[],
            team_id=None,
            user_id=TEST_USER_ID,
            prompt_type="segmentation",
            draft_content={
                "time_source": "transcript_cues",
                "instructions": '{{role "system"}}You log news. {{outputSchema}}{{role "user"}}{{transcript}}',
                "variables": [{"name": "transcript"}],
                "definitions": [
                    {
                        "id": "story",
                        "coverage": "partition",
                        "fields": [{"name": "h", "type": "string", "description": "H"}],
                    }
                ],
            },
        ).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        result = service.compile(pid, values={"transcript": "[cues]"})
        system = result.ir.messages[0].parts[0]
        assert (
            system.cache_boundary and "Timelines" in system.text and '"start_time"' in system.text
        )
        assert result.ir.messages[1].parts[0].text == "[cues]"
        assert result.segmentation.time_source == "transcript_cues"
