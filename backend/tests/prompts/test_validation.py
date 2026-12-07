"""Domain validation tests — segments, the two variable systems, and the gates.

Covers segments, template variables vs slots and their
non-overlap, the binding and cost gates, the output contract + Pegasus segment
definitions, and entity refs.

"""

from __future__ import annotations

import pytest
from domain.errors import (
    BindingGateError,
    CostGateError,
    EntityRefError,
    OutputContractError,
    SegmentDefinitionError,
    SlotValidationError,
    VariableSystemOverlapError,
)
from domain.models import (
    CapabilityRequirements,
    EnforcementMode,
    EntityRef,
    InputModality,
    InvocationContext,
    ModalityIo,
    OutputContract,
    OutputModality,
    PiiPolicy,
    PromptCategory,
    PromptContent,
    SchemaRef,
    SchemaRenderAs,
    Segment,
    SegmentContentType,
    SegmentDefinition,
    SegmentRole,
    Slot,
    SlotSourceBinding,
    SlotType,
    TemplateVariable,
    ToolBinding,
)
from domain.validation import (
    MAX_SEGMENT_DEFINITIONS,
    MAX_SEGMENTS,
    MAX_SLOTS,
    REDACTION_MARKER,
    apply_binding_gate,
    apply_cost_gate,
    collect_awaiting_bindings,
    derive_capability_requirements,
    is_reserved_alias,
    validate_and_merge_slots,
    validate_output_contract,
    validate_segment_definitions,
    validate_segments,
    validate_slots,
    validate_template_variables,
)


def _text_segment(**kw) -> Segment:
    base = {"segment_id": "s1", "role": SegmentRole.USER, "template_body": "Hello"}
    base.update(kw)
    return Segment(**base)


# ===========================================================================
# Slots (render-time values)
# ===========================================================================


class TestSlotDeclarations:
    def test_valid_slots_accepted(self):
        validate_slots([Slot(name="topic"), Slot(name="_private", type=SlotType.NUMBER)])

    def test_invalid_name_rejected(self):
        with pytest.raises(SlotValidationError):
            validate_slots([Slot(name="1bad")])

    def test_duplicate_name_rejected(self):
        with pytest.raises(SlotValidationError, match="Duplicate"):
            validate_slots([Slot(name="topic"), Slot(name="topic")])

    def test_static_slot_requires_default(self):
        """A static slot with no default has no value at any point — reject early."""
        with pytest.raises(SlotValidationError, match="static"):
            validate_slots([Slot(name="tone", source_binding=SlotSourceBinding.STATIC)])

    def test_static_slot_with_default_accepted(self):
        validate_slots(
            [Slot(name="tone", source_binding=SlotSourceBinding.STATIC, default="terse")]
        )

    def test_non_positive_bounds_rejected(self):
        with pytest.raises(SlotValidationError, match="maxLength"):
            validate_slots([Slot(name="s", max_length=0)])
        with pytest.raises(SlotValidationError, match="maxTokens"):
            validate_slots([Slot(name="s", max_tokens=0)])

    def test_slot_limit_enforced(self):
        with pytest.raises(SlotValidationError):
            validate_slots([Slot(name=f"s{i}") for i in range(MAX_SLOTS + 1)])


class TestSlotValues:
    def test_defaults_applied_when_absent(self):
        values, redacted = validate_and_merge_slots([Slot(name="tone", default="calm")], {})
        assert values["tone"] == "calm"
        assert redacted == []

    def test_missing_required_rejected(self):
        with pytest.raises(SlotValidationError, match="Required slot"):
            validate_and_merge_slots([Slot(name="topic", required=True)], {})

    def test_required_with_default_is_satisfied(self):
        values, _ = validate_and_merge_slots(
            [Slot(name="topic", required=True, default="anything")], {}
        )
        assert values["topic"] == "anything"

    def test_optional_slot_resolves_to_none(self):
        values, _ = validate_and_merge_slots([Slot(name="topic")], {})
        assert values["topic"] is None

    def test_type_mismatch_rejected(self):
        with pytest.raises(SlotValidationError, match="must be a number"):
            validate_and_merge_slots([Slot(name="n", type=SlotType.NUMBER)], {"n": "x"})

    def test_bool_is_not_a_number(self):
        """``isinstance(True, int)`` holds in Python; a boolean must not slip through."""
        with pytest.raises(SlotValidationError):
            validate_and_merge_slots([Slot(name="n", type=SlotType.NUMBER)], {"n": True})

    def test_allowed_values_enforced(self):
        slot = Slot(name="tone", allowed_values=["calm", "urgent"])
        with pytest.raises(SlotValidationError):
            validate_and_merge_slots([slot], {"tone": "sarcastic"})
        values, _ = validate_and_merge_slots([slot], {"tone": "calm"})
        assert values["tone"] == "calm"

    def test_numeric_bounds_enforced(self):
        slot = Slot(name="n", type=SlotType.NUMBER, min=1, max=10)
        with pytest.raises(SlotValidationError):
            validate_and_merge_slots([slot], {"n": 0})
        with pytest.raises(SlotValidationError):
            validate_and_merge_slots([slot], {"n": 11})

    def test_array_item_bounds_enforced(self):
        slot = Slot(name="items", type=SlotType.ARRAY, min_items=1, max_items=2)
        with pytest.raises(SlotValidationError):
            validate_and_merge_slots([slot], {"items": []})
        with pytest.raises(SlotValidationError):
            validate_and_merge_slots([slot], {"items": [1, 2, 3]})

    def test_object_type_enforced(self):
        with pytest.raises(SlotValidationError, match="object"):
            validate_and_merge_slots([Slot(name="o", type=SlotType.OBJECT)], {"o": []})

    def test_max_length_truncates(self):
        values, _ = validate_and_merge_slots([Slot(name="s", max_length=5)], {"s": "0123456789"})
        assert values["s"] == "01234"

    def test_max_tokens_truncates_via_char_heuristic(self):
        # 2 tokens ≈ 8 chars under the chars/4 heuristic the renderer also uses.
        values, _ = validate_and_merge_slots([Slot(name="s", max_tokens=2)], {"s": "x" * 40})
        assert len(values["s"]) == 8

    def test_tighter_of_max_length_and_max_tokens_wins(self):
        values, _ = validate_and_merge_slots(
            [Slot(name="s", max_length=3, max_tokens=10)], {"s": "x" * 40}
        )
        assert len(values["s"]) == 3


class TestPiiPolicy:
    def test_allow_passes_pii_through(self):
        values, redacted = validate_and_merge_slots(
            [Slot(name="s", pii_policy=PiiPolicy.ALLOW)], {"s": "me@example.com"}
        )
        assert values["s"] == "me@example.com"
        assert redacted == []

    def test_redact_replaces_and_reports(self):
        values, redacted = validate_and_merge_slots(
            [Slot(name="s", pii_policy=PiiPolicy.REDACT)],
            {"s": "reach me at me@example.com"},
        )
        assert REDACTION_MARKER in values["s"]
        assert "me@example.com" not in values["s"]
        assert redacted == ["s"]

    def test_reject_raises(self):
        with pytest.raises(SlotValidationError, match="piiPolicy=reject"):
            validate_and_merge_slots(
                [Slot(name="s", pii_policy=PiiPolicy.REJECT)], {"s": "SSN 123-45-6789"}
            )

    def test_clean_value_under_reject_is_fine(self):
        values, redacted = validate_and_merge_slots(
            [Slot(name="s", pii_policy=PiiPolicy.REJECT)], {"s": "a summary of the asset"}
        )
        assert values["s"] == "a summary of the asset"
        assert redacted == []

    def test_redaction_happens_before_truncation(self):
        """Truncating first could split an SSN into an unmatchable fragment."""
        values, redacted = validate_and_merge_slots(
            [Slot(name="s", pii_policy=PiiPolicy.REDACT, max_length=200)],
            {"s": "card 4111111111111111 on file"},
        )
        assert "4111111111111111" not in values["s"]
        assert redacted == ["s"]

    def test_redact_walks_into_array_and_object_slots(self):
        """Transcript cues arrive as an array of objects; the text is inside."""
        cues = [
            {"payload": {"label": "call me at 555-123-4567", "speaker": "speaker_0"}},
            {"payload": {"label": "nothing personal here", "speaker": "speaker_1"}},
        ]
        values, redacted = validate_and_merge_slots(
            [Slot(name="cues", type=SlotType.ARRAY, pii_policy=PiiPolicy.REDACT)],
            {"cues": cues},
        )
        assert values["cues"][0]["payload"]["label"] == f"call me at {REDACTION_MARKER}"
        assert values["cues"][0]["payload"]["speaker"] == "speaker_0"
        assert values["cues"][1]["payload"]["label"] == "nothing personal here"
        assert redacted == ["cues"]
        # The caller's list is not mutated in place.
        assert "555-123-4567" in cues[0]["payload"]["label"]

    def test_reject_sees_pii_nested_in_an_object_slot(self):
        with pytest.raises(SlotValidationError, match="piiPolicy=reject"):
            validate_and_merge_slots(
                [Slot(name="o", type=SlotType.OBJECT, pii_policy=PiiPolicy.REJECT)],
                {"o": {"notes": ["fine", {"deep": "ssn 123-45-6789"}]}},
            )

    def test_clean_array_under_reject_is_fine(self):
        values, redacted = validate_and_merge_slots(
            [Slot(name="a", type=SlotType.ARRAY, pii_policy=PiiPolicy.REJECT)],
            {"a": ["one", {"n": 2, "ok": True}]},
        )
        assert values["a"] == ["one", {"n": 2, "ok": True}]
        assert redacted == []


# ===========================================================================
# Template variables + the two-system separation
# ===========================================================================


class TestTemplateVariables:
    def test_structural_pointer_accepted(self):
        validate_template_variables(
            [TemplateVariable(name="body", substitute_into="segments[0].template_body")], []
        )

    def test_name_shared_with_a_slot_rejected(self):
        """One name, one system: frozen structure vs runtime value."""
        with pytest.raises(VariableSystemOverlapError, match="both"):
            validate_template_variables(
                [TemplateVariable(name="topic", substitute_into="segments[0].template_body")],
                [Slot(name="topic")],
            )

    def test_pointer_into_slot_territory_rejected(self):
        with pytest.raises(VariableSystemOverlapError, match="render-time slot field"):
            validate_template_variables(
                [TemplateVariable(name="v", substitute_into="slots[0].default")], []
            )

    def test_pointer_at_a_pii_policy_rejected(self):
        with pytest.raises(VariableSystemOverlapError, match="render-time slot field"):
            validate_template_variables(
                [TemplateVariable(name="v", substitute_into="segments[0].pii_policy")], []
            )

    def test_non_substitutable_prefix_rejected(self):
        with pytest.raises(VariableSystemOverlapError, match="not a"):
            validate_template_variables([TemplateVariable(name="v", substitute_into="status")], [])

    def test_empty_pointer_rejected(self):
        with pytest.raises(VariableSystemOverlapError, match="substituteInto"):
            validate_template_variables([TemplateVariable(name="v", substitute_into="   ")], [])

    def test_invalid_name_rejected(self):
        with pytest.raises(VariableSystemOverlapError, match="must match"):
            validate_template_variables(
                [TemplateVariable(name="1bad", substitute_into="metadata.a")], []
            )

    def test_duplicate_variable_rejected(self):
        with pytest.raises(VariableSystemOverlapError, match="Duplicate"):
            validate_template_variables(
                [
                    TemplateVariable(name="v", substitute_into="metadata.a"),
                    TemplateVariable(name="v", substitute_into="metadata.b"),
                ],
                [],
            )

    def test_all_substitutable_prefixes_accepted(self):
        validate_template_variables(
            [
                TemplateVariable(name="a", substitute_into="segments[0].template_body"),
                TemplateVariable(name="b", substitute_into="output_contract.schema_ref.schema_id"),
                TemplateVariable(name="c", substitute_into="invocation_context.guardrail_ref"),
                TemplateVariable(name="d", substitute_into="metadata.recommended_max_tokens"),
            ],
            [],
        )


# ===========================================================================
# Segments
# ===========================================================================


class TestSegments:
    def test_at_least_one_segment_required(self):
        with pytest.raises(SlotValidationError, match="at least one segment"):
            validate_segments([])

    def test_segment_limit_enforced(self):
        with pytest.raises(SlotValidationError, match="at most"):
            validate_segments([_text_segment(segment_id=f"s{i}") for i in range(MAX_SEGMENTS + 1)])

    def test_duplicate_segment_id_rejected(self):
        with pytest.raises(SlotValidationError, match="Duplicate segment id"):
            validate_segments([_text_segment(), _text_segment()])

    def test_schema_ref_segment_requires_ref_and_render_as(self):
        with pytest.raises(OutputContractError, match="schemaRef"):
            validate_segments([_text_segment(content_type=SegmentContentType.SCHEMA_REF)])
        with pytest.raises(OutputContractError, match="renderAs"):
            validate_segments(
                [
                    _text_segment(
                        content_type=SegmentContentType.SCHEMA_REF,
                        schema_ref=SchemaRef(block_id="s", major=1),
                    )
                ]
            )

    def test_valid_schema_ref_segment_accepted(self):
        validate_segments(
            [
                _text_segment(
                    content_type=SegmentContentType.SCHEMA_REF,
                    schema_ref=SchemaRef(block_id="s", major=1),
                    render_as=SchemaRenderAs.NATURAL_LANGUAGE_SUMMARY,
                )
            ]
        )

    def test_json_schema_segment_requires_a_schema(self):
        with pytest.raises(OutputContractError, match="jsonSchema"):
            validate_segments(
                [_text_segment(content_type=SegmentContentType.JSON_SCHEMA, json_schema={})]
            )

    def test_media_segment_requires_url_or_body(self):
        with pytest.raises(SlotValidationError, match="mediaUrl"):
            validate_segments(
                [_text_segment(content_type=SegmentContentType.VIDEO_REF, template_body="")]
            )

    def test_media_segment_body_may_render_the_url(self):
        validate_segments(
            [
                _text_segment(
                    content_type=SegmentContentType.VIDEO_REF, template_body="{{asset_url}}"
                )
            ]
        )


class TestEntityRefs:
    def _entity_segment(self, refs: list[EntityRef]) -> Segment:
        return _text_segment(content_type=SegmentContentType.ENTITY_REF, entity_refs=refs)

    def test_entity_segment_requires_a_ref(self):
        with pytest.raises(EntityRefError, match="at least"):
            validate_segments([self._entity_segment([])])

    def test_co_presence_multiple_refs_accepted(self):
        validate_segments([self._entity_segment([EntityRef(name="alice"), EntityRef(name="bob")])])

    def test_name_needing_escaping_rejected(self):
        """The name is interpolated as ``<@name>``; it must never need escaping."""
        with pytest.raises(EntityRefError, match="<@name>"):
            validate_segments([self._entity_segment([EntityRef(name="alice smith")])])

    def test_duplicate_entity_name_in_one_segment_rejected(self):
        with pytest.raises(EntityRefError, match="Duplicate"):
            validate_segments(
                [self._entity_segment([EntityRef(name="alice"), EntityRef(name="alice")])]
            )

    def test_too_many_refs_rejected(self):
        with pytest.raises(EntityRefError, match="more than"):
            validate_segments([self._entity_segment([EntityRef(name=f"e{i}") for i in range(11)])])


# ===========================================================================
# Output contract + segment definitions
# ===========================================================================


class TestOutputContract:
    def test_none_is_valid(self):
        validate_output_contract(None)

    def test_requires_a_schema_source(self):
        with pytest.raises(OutputContractError, match="either"):
            validate_output_contract(OutputContract())

    def test_both_ref_and_inline_rejected(self):
        with pytest.raises(OutputContractError, match="not both"):
            validate_output_contract(
                OutputContract(
                    schema_ref=SchemaRef(block_id="s", major=1),
                    json_schema={"type": "object"},
                )
            )

    def test_inline_schema_accepted(self):
        validate_output_contract(OutputContract(json_schema={"type": "object"}))

    def test_pinned_ref_accepted(self):
        validate_output_contract(OutputContract(schema_ref=SchemaRef(block_id="s", major=2)))

    def test_ref_requires_a_major_line(self):
        with pytest.raises(OutputContractError, match="MAJOR"):
            validate_output_contract(OutputContract(schema_ref=SchemaRef(block_id="s", major=0)))

    def test_segment_definitions_without_the_matching_mode_rejected(self):
        with pytest.raises(OutputContractError, match="only valid with"):
            validate_output_contract(
                OutputContract(
                    json_schema={"type": "object"},
                    enforcement_mode=EnforcementMode.NATIVE_STRUCTURED_OUTPUT,
                    segment_definitions=[
                        SegmentDefinition(name="scenes", fields={"a": {"type": "string"}})
                    ],
                )
            )

    def test_pass_count_must_equal_definition_count(self):
        """Each definition is a full pass over the media; the count is the cost."""
        with pytest.raises(OutputContractError, match="must equal"):
            validate_output_contract(
                OutputContract(
                    json_schema={"type": "object"},
                    enforcement_mode=EnforcementMode.SEGMENT_DEFINITION_ARRAY,
                    pass_count=1,
                    segment_definitions=[
                        SegmentDefinition(name="scenes", fields={"a": {"type": "string"}}),
                        SegmentDefinition(name="logos", fields={"b": {"type": "number"}}),
                    ],
                )
            )

    def test_matching_pass_count_accepted(self):
        validate_output_contract(
            OutputContract(
                json_schema={"type": "object"},
                enforcement_mode=EnforcementMode.SEGMENT_DEFINITION_ARRAY,
                pass_count=2,
                segment_definitions=[
                    SegmentDefinition(name="scenes", fields={"a": {"type": "string"}}),
                    SegmentDefinition(name="logos", fields={"b": {"type": "number"}}),
                ],
            )
        )

    def test_pass_count_must_be_positive(self):
        with pytest.raises(OutputContractError, match="passCount"):
            validate_output_contract(OutputContract(json_schema={"type": "object"}, pass_count=0))


class TestSegmentDefinitions:
    def test_empty_rejected(self):
        with pytest.raises(SegmentDefinitionError, match="at least one"):
            validate_segment_definitions([])

    def test_definition_limit_enforced(self):
        definitions = [
            SegmentDefinition(name=f"d{i}", fields={f"f{i}": {"type": "string"}})
            for i in range(MAX_SEGMENT_DEFINITIONS + 1)
        ]
        with pytest.raises(SegmentDefinitionError, match="At most"):
            validate_segment_definitions(definitions)

    def test_field_limit_per_definition_enforced(self):
        fields = {f"f{i}": {"type": "string"} for i in range(21)}
        with pytest.raises(SegmentDefinitionError, match="fields"):
            validate_segment_definitions([SegmentDefinition(name="d", fields=fields)])

    def test_enum_value_limit_enforced(self):
        fields = {"kind": {"type": "string", "enum": [f"v{i}" for i in range(101)]}}
        with pytest.raises(SegmentDefinitionError, match="enum values"):
            validate_segment_definitions([SegmentDefinition(name="d", fields=fields)])

    def test_identical_shapes_must_be_consolidated(self):
        """Duplicated shapes multiply cost without adding information."""
        shape = {"label": {"type": "string"}, "confidence": {"type": "number"}}
        with pytest.raises(SegmentDefinitionError, match="consolidated"):
            validate_segment_definitions(
                [
                    SegmentDefinition(name="logos", fields=dict(shape)),
                    SegmentDefinition(name="products", fields=dict(shape)),
                ]
            )

    def test_enum_members_do_not_make_a_shape_distinct(self):
        with pytest.raises(SegmentDefinitionError, match="consolidated"):
            validate_segment_definitions(
                [
                    SegmentDefinition(
                        name="logos", fields={"kind": {"type": "string", "enum": ["nike"]}}
                    ),
                    SegmentDefinition(
                        name="products", fields={"kind": {"type": "string", "enum": ["shoe"]}}
                    ),
                ]
            )

    def test_distinct_shapes_accepted(self):
        validate_segment_definitions(
            [
                SegmentDefinition(name="scenes", fields={"summary": {"type": "string"}}),
                SegmentDefinition(
                    name="logos",
                    fields={"label": {"type": "string"}, "box": {"type": "array"}},
                ),
            ]
        )

    def test_duplicate_name_rejected(self):
        with pytest.raises(SegmentDefinitionError, match="Duplicate"):
            validate_segment_definitions(
                [
                    SegmentDefinition(name="d", fields={"a": {"type": "string"}}),
                    SegmentDefinition(name="d", fields={"b": {"type": "number"}}),
                ]
            )

    def test_unnamed_definition_rejected(self):
        with pytest.raises(SegmentDefinitionError, match="name"):
            validate_segment_definitions([SegmentDefinition(name="")])

    def test_non_positive_max_tokens_rejected(self):
        with pytest.raises(SegmentDefinitionError, match="maxTokens"):
            validate_segment_definitions(
                [SegmentDefinition(name="d", fields={"a": {"type": "string"}}, max_tokens=0)]
            )


# ===========================================================================
# Derived capability requirements
# ===========================================================================


class TestDeriveCapabilities:
    def test_single_roleless_text_segment_needs_nothing(self):
        content = PromptContent(
            segments=[_text_segment(role=SegmentRole.NONE)],
            modality_io=ModalityIo(input=[InputModality.TEXT], output=[OutputModality.TEXT]),
        )
        caps = derive_capability_requirements(content)
        assert not caps.needs_roles
        assert not caps.needs_multimodal
        assert not caps.needs_json_output

    def test_single_user_segment_does_not_need_roles(self):
        """One user turn is expressible on a destination with no role concept."""
        content = PromptContent(segments=[_text_segment(role=SegmentRole.USER)])
        assert not derive_capability_requirements(content).needs_roles

    def test_two_distinct_roles_need_roles(self):
        content = PromptContent(
            segments=[
                _text_segment(segment_id="a", role=SegmentRole.USER),
                _text_segment(segment_id="b", role=SegmentRole.ASSISTANT),
            ]
        )
        assert derive_capability_requirements(content).needs_roles

    def test_a_lone_system_segment_needs_roles(self):
        """A destination with no roles has nowhere to put a system instruction."""
        content = PromptContent(segments=[_text_segment(role=SegmentRole.SYSTEM)])
        assert derive_capability_requirements(content).needs_roles

    def test_none_role_does_not_count_toward_the_role_requirement(self):
        content = PromptContent(
            segments=[
                _text_segment(segment_id="a", role=SegmentRole.NONE),
                _text_segment(segment_id="b", role=SegmentRole.USER),
            ]
        )
        assert not derive_capability_requirements(content).needs_roles

    def test_media_segment_needs_multimodal(self):
        content = PromptContent(
            segments=[
                _text_segment(
                    content_type=SegmentContentType.VIDEO_REF, media_url="s3://bucket/a.mp4"
                )
            ]
        )
        assert derive_capability_requirements(content).needs_multimodal

    def test_non_text_input_modality_needs_multimodal(self):
        content = PromptContent(
            segments=[_text_segment()],
            modality_io=ModalityIo(input=[InputModality.TEXT, InputModality.IMAGE]),
        )
        assert derive_capability_requirements(content).needs_multimodal

    def test_output_contract_needs_json_output(self):
        content = PromptContent(
            segments=[_text_segment()],
            output_contract=OutputContract(json_schema={"type": "object"}),
        )
        assert derive_capability_requirements(content).needs_json_output

    def test_json_output_modality_needs_json_output(self):
        content = PromptContent(
            segments=[_text_segment()], modality_io=ModalityIo(output=[OutputModality.JSON])
        )
        assert derive_capability_requirements(content).needs_json_output

    def test_tool_bindings_need_tool_use(self):
        content = PromptContent(
            segments=[_text_segment()],
            invocation_context=InvocationContext(tool_bindings=[ToolBinding(name="search")]),
        )
        assert derive_capability_requirements(content).needs_tool_use

    def test_entity_ref_needs_anchor_and_multimodal(self):
        content = PromptContent(
            segments=[
                _text_segment(
                    content_type=SegmentContentType.ENTITY_REF,
                    entity_refs=[EntityRef(name="alice")],
                )
            ]
        )
        caps = derive_capability_requirements(content)
        assert caps.needs_entity_anchor
        assert caps.needs_multimodal

    def test_timecoded_output_needs_time_based_segmentation(self):
        content = PromptContent(
            segments=[_text_segment()],
            modality_io=ModalityIo(output=[OutputModality.TIMECODED_SEGMENTS]),
        )
        assert derive_capability_requirements(content).needs_time_based_segmentation

    def test_video_analysis_category_needs_time_based_segmentation(self):
        content = PromptContent(segments=[_text_segment()], category=PromptCategory.VIDEO_ANALYSIS)
        assert derive_capability_requirements(content).needs_time_based_segmentation

    def test_time_ranged_segment_definition_needs_time_based_segmentation(self):
        content = PromptContent(
            segments=[_text_segment()],
            output_contract=OutputContract(
                json_schema={"type": "object"},
                enforcement_mode=EnforcementMode.SEGMENT_DEFINITION_ARRAY,
                pass_count=1,
                segment_definitions=[
                    SegmentDefinition(
                        name="scenes",
                        fields={"summary": {"type": "string"}},
                        time_ranges=[{"start": 0, "end": 30}],
                    )
                ],
            ),
        )
        assert derive_capability_requirements(content).needs_time_based_segmentation

    def test_segment_definition_array_needs_segmentation_without_time_ranges(self):
        """The mode alone implies the capability — time ranges are a detail within it.

        Pegasus is the only destination that supports ``segment_definition_array``
        and the only one advertising ``supportsTimeBasedSegmentation``. Deriving
        ``False`` here would let the capability gate route a Pegasus-only prompt to
        a destination that cannot honour the mode at all.
        """
        content = PromptContent(
            segments=[_text_segment()],
            output_contract=OutputContract(
                json_schema={"type": "object"},
                enforcement_mode=EnforcementMode.SEGMENT_DEFINITION_ARRAY,
                pass_count=1,
                segment_definitions=[
                    SegmentDefinition(
                        name="scenes",
                        fields={"summary": {"type": "string"}},
                    )
                ],
            ),
        )
        assert derive_capability_requirements(content).needs_time_based_segmentation

    def test_streaming_is_the_one_declared_flag_carried_through(self):
        """Nothing in the content reveals streaming intent, so it stays authored."""
        content = PromptContent(
            segments=[_text_segment()],
            capability_requirements=CapabilityRequirements(needs_streaming=True),
        )
        assert derive_capability_requirements(content).needs_streaming

    def test_declared_capabilities_cannot_understate_the_content(self):
        """Derivation ignores what the author asserted — otherwise flags drift."""
        content = PromptContent(
            segments=[
                _text_segment(segment_id="a", role=SegmentRole.SYSTEM),
                _text_segment(segment_id="b", role=SegmentRole.USER),
            ],
            capability_requirements=CapabilityRequirements(needs_roles=False),
        )
        assert derive_capability_requirements(content).needs_roles


# ===========================================================================
# Gates
# ===========================================================================


class TestCostGate:
    def test_within_threshold_passes(self):
        apply_cost_gate(OutputContract(json_schema={"a": 1}, pass_count=3), threshold=6)

    def test_at_threshold_passes(self):
        apply_cost_gate(OutputContract(json_schema={"a": 1}, pass_count=6), threshold=6)

    def test_above_threshold_rejected(self):
        with pytest.raises(CostGateError) as exc:
            apply_cost_gate(OutputContract(json_schema={"a": 1}, pass_count=12), threshold=6)
        assert exc.value.pass_count == 12
        assert exc.value.threshold == 6
        assert exc.value.error_code == "PROMPTS-022"

    def test_no_contract_is_free(self):
        apply_cost_gate(None, threshold=1)


class TestBindingGate:
    def _content_with_unbound_variable(self) -> PromptContent:
        return PromptContent(
            segments=[_text_segment()],
            template_variables=[
                TemplateVariable(
                    name="body", substitute_into="segments[0].template_body", required=True
                )
            ],
        )

    def test_unbound_required_template_variable_blocks_publish(self):
        with pytest.raises(BindingGateError) as exc:
            apply_binding_gate(
                self._content_with_unbound_variable(), binding_types={"template_variable"}
            )
        assert exc.value.awaiting_bindings[0]["placeholder"] == "body"
        assert exc.value.error_code == "PROMPTS-021"

    def test_bound_variable_passes(self):
        content = PromptContent(
            segments=[_text_segment()],
            template_variables=[
                TemplateVariable(
                    name="body", substitute_into="segments[0].template_body", value="Hi"
                )
            ],
        )
        apply_binding_gate(content, binding_types={"template_variable"})

    def test_optional_unbound_variable_passes(self):
        content = PromptContent(
            segments=[_text_segment()],
            template_variables=[
                TemplateVariable(
                    name="body", substitute_into="segments[0].template_body", required=False
                )
            ],
        )
        apply_binding_gate(content, binding_types={"template_variable"})

    def test_guardrail_placeholder_does_not_block_publish(self):
        """A guardrail is tenant-local and resolved by the caller, not at publish."""
        content = PromptContent(
            segments=[_text_segment()],
            invocation_context=InvocationContext(guardrail_ref="$tenant_guardrail"),
        )
        apply_binding_gate(content, binding_types={"template_variable"})
        awaiting = collect_awaiting_bindings(content)
        assert [b["binding_type"] for b in awaiting] == ["guardrail"]

    def test_guardrail_blocks_when_it_is_in_scope(self):
        content = PromptContent(
            segments=[_text_segment()],
            invocation_context=InvocationContext(guardrail_ref="$tenant_guardrail"),
        )
        with pytest.raises(BindingGateError):
            apply_binding_gate(content, binding_types=None)

    def test_concrete_guardrail_is_not_awaiting(self):
        content = PromptContent(
            segments=[_text_segment()],
            invocation_context=InvocationContext(guardrail_ref="gr-abc123"),
        )
        assert collect_awaiting_bindings(content) == []


class TestReservedAliases:
    def test_latest_is_reserved(self):
        assert is_reserved_alias("latest")

    def test_production_is_not(self):
        assert not is_reserved_alias("production")


class TestFindUnsubstitutedRefs:
    """``{{ref:…}}`` is the Templates Service's placeholder; none may survive publish."""

    def test_reports_refs_wherever_they_sit_with_their_path(self):
        from domain.models import OutputContract, PromptContent, SchemaRef, Segment
        from domain.validation import find_unsubstituted_refs

        content = PromptContent(
            segments=[
                Segment(segment_id="frame", content_type="image_ref", media_url="{{ref:asset.x}}"),
                Segment(
                    segment_id="shape",
                    content_type="schema_ref",
                    schema_ref=SchemaRef(block_id="{{ ref:schema.review.output }}", major=1),
                    render_as="json_schema_verbatim",
                ),
            ],
            output_contract=OutputContract(
                schema_ref=SchemaRef(block_id="{{ref:schema.review.output}}", major=1)
            ),
        )
        found = find_unsubstituted_refs(content)
        paths = {path for path, _ in found}
        assert paths == {
            "segments[0].media_url",
            "segments[1].schema_ref.block_id",
            "output_contract.schema_ref.block_id",
        }
        assert all(ph.startswith("{{") and "ref:" in ph for _, ph in found)

    def test_clean_content_reports_nothing(self):
        from domain.models import OutputContract, PromptContent, SchemaRef, Segment
        from domain.validation import find_unsubstituted_refs

        content = PromptContent(
            segments=[
                Segment(segment_id="s", template_body="Hello {{name}} and {{#if x}}y{{/if}}")
            ],
            output_contract=OutputContract(schema_ref=SchemaRef(block_id="01HXYZ", major=1)),
        )
        assert find_unsubstituted_refs(content) == []


class TestOutputContractSegments:
    def test_a_segment_rendering_the_contract_needs_a_contract(self):
        from domain.errors import OutputContractError
        from domain.models import OutputContract, PromptContent, Segment
        from domain.validation import validate_output_contract_segments

        bare = PromptContent(segments=[Segment(segment_id="shape", content_type="output_contract")])
        with pytest.raises(OutputContractError) as exc:
            validate_output_contract_segments(bare)
        assert "shape" in str(exc.value)
        # A contract with nothing renderable is the same fault.
        with pytest.raises(OutputContractError):
            validate_output_contract_segments(
                PromptContent(
                    segments=[Segment(segment_id="shape", content_type="output_contract")],
                    output_contract=OutputContract(),
                )
            )
        # With a schema, fine; and with no such segment, nothing to check.
        validate_output_contract_segments(
            PromptContent(
                segments=[Segment(segment_id="shape", content_type="output_contract")],
                output_contract=OutputContract(json_schema={"type": "object"}),
            )
        )
        validate_output_contract_segments(PromptContent(segments=[Segment(segment_id="t")]))
