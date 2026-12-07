"""Schema-bound segment definitions: Pegasus fields built from the lane's block.

Publish joins the block's described fields (name, type, vocabulary) with the prompt's
field guidance (instruction, value meanings) and FREEZES the result against the major it
resolved. A draft compile expands fresh so a preview shows what publish would freeze.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain.errors import OutputContractError, SegmentDefinitionError
from domain.models import SegmentDefinition
from domain.segment_binding import derive_segment_json_schema, expand_bound_definition
from domain.services import PromptService
from domain.validation import validate_output_contract
from infra.repositories import PromptRepository

TABLE = "test-prompts-table"
TENANT = "t-test"
USER = "u-test"

BLOCK_FIELDS: list[dict[str, Any]] = [
    {"name": "label", "type": "string", "description": "", "enum": None},
    {"name": "headline", "type": "string", "description": "A short title.", "enum": None},
    {
        "name": "storyType",
        "type": "enum",
        "description": "",
        "enum": ["report", "live_shot"],
    },
    {"name": "people", "type": "array", "itemType": "string", "description": "", "enum": None},
    {"name": "storyRef", "type": "reference", "description": "", "enum": None},
]

GUIDANCE = {
    "headline": "A news-ticker headline, from the chyron",
    "storyType": {
        "description": "The format that fills most of the segment",
        "values": {"report": "a pre-produced package", "live_shot": "a live correspondent"},
    },
    "people": "Full names as shown in lower thirds",
}


def _bound(**overrides) -> SegmentDefinition:
    data = {
        "name": "news_story",
        "prompt": "Split into stories.",
        "schema_binding": {"namespace": "editorial.stories"},
        "field_guidance": GUIDANCE,
    }
    data.update(overrides)
    return SegmentDefinition.model_validate(data)


class TestExpansion:
    def test_fields_take_the_blocks_names_types_and_vocabulary(self):
        expanded = expand_bound_definition(
            _bound(), block_id="blk-1", major=4, block_fields=BLOCK_FIELDS
        )
        assert list(expanded.fields) == ["headline", "storyType", "people"]
        assert expanded.fields["headline"] == {
            "type": "string",
            "description": "A news-ticker headline, from the chyron",
        }
        story = expanded.fields["storyType"]
        assert story["type"] == "string"
        assert story["enum"] == ["report", "live_shot"]
        # Each value's meaning follows the instruction, one sentence per value.
        assert story["description"] == (
            "The format that fills most of the segment. report = a pre-produced package. "
            "live_shot = a live correspondent."
        )
        assert expanded.fields["people"]["items"] == {"type": "string"}
        # The binding is pinned to what was resolved.
        assert (expanded.schema_binding.block_id, expanded.schema_binding.major) == ("blk-1", 4)

    def test_the_catalog_description_is_the_fallback_instruction(self):
        expanded = expand_bound_definition(
            _bound(field_guidance={"headline": {"description": ""}}),
            block_id="b",
            major=1,
            block_fields=BLOCK_FIELDS,
        )
        assert expanded.fields["headline"]["description"] == "A short title."

    def test_every_problem_is_reported_at_once(self):
        guidance = {
            "headlin": "typo",
            "storyType": {"description": "x", "values": {"report": "r", "analysis": "a"}},
            "storyRef": "a reference",
            "label": {"description": "", "values": {"a": "b"}},
        }
        with pytest.raises(SegmentDefinitionError) as caught:
            expand_bound_definition(
                _bound(field_guidance=guidance), block_id="b", major=1, block_fields=BLOCK_FIELDS
            )
        message = str(caught.value)
        assert "'headlin' is not a field" in message
        assert "no meaning for ['live_shot']" in message
        assert "explains ['analysis']" in message
        assert "'storyRef' is a 'reference' field" in message
        assert "'label' has no instruction" in message

    def test_values_on_a_field_without_a_vocabulary_point_at_the_block(self):
        with pytest.raises(SegmentDefinitionError, match="narrow the block member"):
            expand_bound_definition(
                _bound(field_guidance={"headline": {"description": "x", "values": {"a": "b"}}}),
                block_id="b",
                major=1,
                block_fields=BLOCK_FIELDS,
            )

    def test_an_over_long_description_is_refused(self):
        with pytest.raises(SegmentDefinitionError, match="at most 2000"):
            expand_bound_definition(
                _bound(field_guidance={"headline": "x" * 2001}),
                block_id="b",
                major=1,
                block_fields=BLOCK_FIELDS,
            )

    def test_the_documentary_json_schema_mirrors_the_fields(self):
        expanded = expand_bound_definition(
            _bound(), block_id="b", major=1, block_fields=BLOCK_FIELDS
        )
        schema = derive_segment_json_schema([expanded])
        metadata = schema["properties"]["news_story"]["items"]["properties"]["metadata"]
        assert metadata["properties"]["storyType"] == {
            "type": "string",
            "enum": ["report", "live_shot"],
        }


class TestContractShape:
    def test_an_all_bound_segment_contract_needs_no_hand_written_json_schema(self):
        from domain.models import OutputContract

        validate_output_contract(
            OutputContract.model_validate(
                {
                    "enforcement_mode": "segment_definition_array",
                    "pass_count": 1,
                    "segment_definitions": [_bound().model_dump()],
                }
            )
        )

    def test_guidance_without_a_binding_is_refused(self):
        from domain.models import OutputContract

        with pytest.raises(SegmentDefinitionError, match="no schemaBinding"):
            validate_output_contract(
                OutputContract.model_validate(
                    {
                        "json_schema": {"type": "object"},
                        "enforcement_mode": "segment_definition_array",
                        "pass_count": 1,
                        "segment_definitions": [
                            {"name": "a", "fields": {}, "field_guidance": {"x": "y"}}
                        ],
                    }
                )
            )


class FakeFieldsGateway:
    def __init__(self, *, raises: Exception | None = None):
        self.calls: list[dict[str, Any]] = []
        self._raises = raises

    def resolve(self, *, block_id, major, allow_deprecated=True):
        return {"type": "object"}

    def resolve_block_fields(self, *, namespace, major=None, allow_deprecated=True):
        self.calls.append(
            {"namespace": namespace, "major": major, "allow_deprecated": allow_deprecated}
        )
        if self._raises is not None:
            raise self._raises
        return "blk-stories", 4, BLOCK_FIELDS


def _service(ddb, gateway) -> PromptService:
    return PromptService(
        PromptRepository(TABLE, TENANT, dynamodb_resource=ddb), schema_gateway=gateway
    )


def _content() -> dict[str, Any]:
    return {
        "category": "video_analysis",
        "segments": [{"segment_id": "task", "template_body": "Segment the programme."}],
        "output_contract": {
            "enforcement_mode": "segment_definition_array",
            "pass_count": 1,
            "segment_definitions": [_bound().model_dump(mode="json")],
        },
    }


@pytest.fixture
def quiet_events(monkeypatch):
    import domain.services as services_module

    monkeypatch.setattr(services_module, "publish_event", lambda event: None)


class TestPublishAndCompile:
    def test_publish_freezes_the_expanded_fields_and_the_pinned_major(
        self, ddb_resource, quiet_events
    ):
        gateway = FakeFieldsGateway()
        service = _service(ddb_resource, gateway)
        prompt_id = service.create_prompt(
            name="News",
            description="",
            tags=[],
            team_id=None,
            draft_content=_content(),
            user_id=USER,
        ).prompt_id
        version = service.publish_version(prompt_id, "v1", USER)

        [definition] = version.output_contract.segment_definitions
        assert list(definition.fields) == ["headline", "storyType", "people"]
        assert definition.schema_binding.block_id == "blk-stories"
        assert definition.schema_binding.major == 4
        assert version.output_contract.json_schema["properties"]["news_story"]
        # A new binding with no major pins the newest ACTIVE one, deprecated refused.
        assert gateway.calls[-1] == {
            "namespace": "editorial.stories",
            "major": None,
            "allow_deprecated": True,
        }

        # Compiling the version uses what publish froze: no second resolution.
        calls = len(gateway.calls)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={})
        assert list(result.output_contract.segment_definitions[0].fields) == [
            "headline",
            "storyType",
            "people",
        ]
        assert len(gateway.calls) == calls

    def test_a_draft_preview_expands_fresh(self, ddb_resource, quiet_events):
        gateway = FakeFieldsGateway()
        service = _service(ddb_resource, gateway)
        prompt_id = service.create_prompt(
            name="News",
            description="",
            tags=[],
            team_id=None,
            draft_content=_content(),
            user_id=USER,
        ).prompt_id
        result = service.compile_draft(prompt_id, {})
        assert result.output_contract.segment_definitions[0].fields["storyType"]["enum"] == [
            "report",
            "live_shot",
        ]

    def test_publish_fails_closed_when_the_block_cannot_be_resolved(
        self, ddb_resource, quiet_events
    ):
        service = _service(ddb_resource, FakeFieldsGateway(raises=OutputContractError("down")))
        prompt_id = service.create_prompt(
            name="News",
            description="",
            tags=[],
            team_id=None,
            draft_content=_content(),
            user_id=USER,
        ).prompt_id
        with pytest.raises(OutputContractError):
            service.publish_version(prompt_id, "v1", USER)
        assert service.list_versions(prompt_id) == []


class TestWireShape:
    def test_camel_case_binding_and_guidance_round_trip_without_touching_user_keys(self):
        from models import OutputContractRequest, OutputContractResponse

        wire = {
            "enforcementMode": "segment_definition_array",
            "passCount": 1,
            "segmentDefinitions": [
                {
                    "name": "news_story",
                    "schemaBinding": {"namespace": "editorial.stories"},
                    "fieldGuidance": {
                        "storyType": {
                            "description": "Format",
                            "values": {"live_shot": "a live correspondent"},
                        },
                        "keyQuote": "Verbatim quote",
                    },
                }
            ],
        }
        request = OutputContractRequest.model_validate(wire)
        from domain.models import OutputContract

        domain = OutputContract.model_validate(request.model_dump())
        definition = domain.segment_definitions[0]
        assert definition.schema_binding.namespace == "editorial.stories"
        assert definition.field_guidance["storyType"].values == {
            "live_shot": "a live correspondent"
        }
        assert definition.field_guidance["keyQuote"] == "Verbatim quote"

        back = OutputContractResponse.model_validate(domain.model_dump()).model_dump(
            by_alias=True, mode="json"
        )
        out = back["segmentDefinitions"][0]
        assert out["schemaBinding"]["namespace"] == "editorial.stories"
        assert out["fieldGuidance"]["storyType"]["values"] == {"live_shot": "a live correspondent"}


class TestFieldOrderSurvivesStorage:
    """A DynamoDB map loses key order; the model writes fields in order, so it matters."""

    ORDER = ["people", "headline", "storyType"]  # deliberately not alphabetical

    def _guidance(self):
        return {name: GUIDANCE[name] for name in self.ORDER}

    def test_the_stored_order_list_restores_a_scrambled_map(self):
        scrambled = {
            "name": "d",
            "fields": {"b": {}, "a": {}, "c": {}},
            "field_order": ["c", "a", "b"],
        }
        assert list(SegmentDefinition.model_validate(scrambled).fields) == ["c", "a", "b"]

    def test_an_order_list_that_disagrees_with_the_map_is_ignored(self):
        data = {"name": "d", "fields": {"a": {}, "b": {}}, "field_order": ["a", "z"]}
        assert list(SegmentDefinition.model_validate(data).fields) == ["a", "b"]

    def test_every_dump_records_the_current_order_even_after_model_copy(self):
        definition = SegmentDefinition(name="d", fields={"x": {}, "y": {}})
        copied = definition.model_copy(update={"fields": {"y": {}, "x": {}}})
        assert copied.model_dump()["field_order"] == ["y", "x"]

    def test_draft_and_published_version_keep_the_authored_order(self, ddb_resource, quiet_events):
        content = _content()
        definition = content["output_contract"]["segment_definitions"][0]
        definition["field_guidance"] = self._guidance()
        # The dumped fixture carries the ORIGINAL order list; an edited map must not be
        # sent with a stale one (the API request model does not accept it at all).
        definition.pop("guidance_order", None)
        definition.pop("field_order", None)
        service = _service(ddb_resource, FakeFieldsGateway())
        prompt_id = service.create_prompt(
            name="News",
            description="",
            tags=[],
            team_id=None,
            draft_content=content,
            user_id=USER,
        ).prompt_id
        draft = service.get_draft(prompt_id)
        assert list(draft.output_contract.segment_definitions[0].field_guidance) == self.ORDER

        service.publish_version(prompt_id, "v1", USER)
        stored = service.get_version(prompt_id, 1).output_contract.segment_definitions[0]
        assert list(stored.fields) == self.ORDER
        assert list(stored.field_guidance) == self.ORDER
        compiled = service.compile(prompt_id, alias=None, version=None, slot_values={})
        assert list(compiled.output_contract.segment_definitions[0].fields) == self.ORDER
