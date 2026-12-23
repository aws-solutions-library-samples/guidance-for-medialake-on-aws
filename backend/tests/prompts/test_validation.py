"""Content shape, reported validation, render-time values and derived needs."""

from __future__ import annotations

import pytest
from domain.errors import (
    ContentValidationError,
    CostGateError,
    SegmentDefinitionError,
    SlotValidationError,
    VariantsNotAvailableError,
)
from domain.models import (
    Definition,
    MediaCount,
    Output,
    PromptContent,
    Variable,
)
from domain.validation import (
    MAX_CONTENT_BYTES,
    MAX_DEFINITIONS,
    MAX_MEDIA_VARIABLES,
    MAX_VARIABLES,
    apply_cost_gate,
    content_bytes,
    derive_needs,
    validate_and_merge_values,
    validate_content,
    validate_label_name,
    validate_shape,
)


def field(name, type_="string", **extra):
    return {"name": name, "type": type_, "description": "d", **extra}


class TestShape:
    def test_variants_is_reserved(self):
        with pytest.raises(VariantsNotAvailableError, match="not available yet"):
            validate_shape(PromptContent(body="x", variants={"claude": "y"}))

    def test_json_needs_a_schema(self):
        with pytest.raises(ContentValidationError, match="output schema"):
            validate_shape(PromptContent(body="x", produces="json"))

    def test_output_needs_exactly_one_schema_source(self):
        with pytest.raises(ContentValidationError, match="exactly one"):
            validate_shape(PromptContent(body="x", produces="json", output=Output()))
        with pytest.raises(ContentValidationError, match="exactly one"):
            validate_shape(
                PromptContent(
                    body="x",
                    produces="json",
                    output=Output(json_schema={}, schema_ref={"block_id": "b", "major": 1}),
                )
            )

    def test_output_schema_needs_json(self):
        with pytest.raises(ContentValidationError, match="produces: json"):
            validate_shape(PromptContent(body="x", output=Output(json_schema={"type": "object"})))

    def test_standard_has_no_definitions_or_instructions(self):
        with pytest.raises(ContentValidationError, match="no definitions"):
            validate_shape(
                PromptContent(body="x", definitions=[Definition(id="d", fields=[field("a")])])
            )
        with pytest.raises(ContentValidationError, match="body, not instructions"):
            validate_shape(PromptContent(body="x", instructions="y"))

    def test_video_model_segmentation_refuses_instructions(self):
        with pytest.raises(ContentValidationError, match="Pegasus rejects free text"):
            validate_shape(
                PromptContent(
                    prompt_type="segmentation",
                    instructions="x",
                    definitions=[Definition(id="d", fields=[field("a")])],
                )
            )

    def test_segmentation_has_no_body_or_output(self):
        defs = [Definition(id="d", fields=[field("a")])]
        with pytest.raises(ContentValidationError, match="instructions, not a body"):
            validate_shape(PromptContent(prompt_type="segmentation", body="x", definitions=defs))
        with pytest.raises(ContentValidationError, match="output is its definitions"):
            validate_shape(
                PromptContent(
                    prompt_type="segmentation", definitions=defs, output=Output(json_schema={})
                )
            )

    def test_segment_duration_bounds(self):
        defs = [Definition(id="d", fields=[field("a")])]
        with pytest.raises(ContentValidationError, match="max must be >= min"):
            validate_shape(
                PromptContent(
                    prompt_type="segmentation",
                    definitions=defs,
                    segment_duration={"min": 10, "max": 5},
                )
            )

    def test_content_size_limit(self):
        big = PromptContent(body="x" * (MAX_CONTENT_BYTES + 1))
        assert content_bytes(big) > MAX_CONTENT_BYTES
        with pytest.raises(ContentValidationError, match="bytes"):
            validate_shape(big)


class TestVariables:
    def test_limits(self):
        with pytest.raises(ContentValidationError, match=f"At most {MAX_VARIABLES}"):
            validate_shape(
                PromptContent(variables=[Variable(name=f"v{i}") for i in range(MAX_VARIABLES + 1)])
            )
        with pytest.raises(ContentValidationError, match=f"At most {MAX_MEDIA_VARIABLES}"):
            validate_shape(
                PromptContent(
                    variables=[
                        Variable(name=f"v{i}", type="image") for i in range(MAX_MEDIA_VARIABLES + 1)
                    ]
                )
            )

    def test_names_are_identifiers_and_unique(self):
        with pytest.raises(ContentValidationError, match="identifier"):
            validate_shape(PromptContent(variables=[Variable(name="bad name")]))
        with pytest.raises(ContentValidationError, match="Duplicate"):
            validate_shape(PromptContent(variables=[Variable(name="a"), Variable(name="a")]))

    def test_dotted_item_declaration_is_allowed(self):
        validate_shape(
            PromptContent(
                variables=[
                    Variable(name="shots", type="list"),
                    Variable(name="shots.frames", type="image"),
                ]
            )
        )

    def test_media_defaults(self):
        v = Variable(name="p", type="image")
        assert v.purpose == "context" and v.count == MediaCount(min=1, max=1)
        assert v.effective_accepts == "proxy"
        assert Variable(name="m", type="image", purpose="mask").effective_accepts == "original"
        assert Variable(name="a", type="audio", purpose="voice").effective_accepts == "original"
        assert Variable(name="a", type="audio").effective_accepts == "proxy"

    def test_media_count_and_strength_bounds(self):
        with pytest.raises(ContentValidationError, match="count"):
            validate_shape(
                PromptContent(
                    variables=[Variable(name="p", type="image", count=MediaCount(min=3, max=2))]
                )
            )
        with pytest.raises(ContentValidationError, match="strength"):
            validate_shape(
                PromptContent(variables=[Variable(name="p", type="image", strength=1.5)])
            )

    @pytest.mark.parametrize(
        ("type_", "purpose"),
        [
            ("image", "voice"),
            ("video", "first_frame"),
            ("audio", "mask"),
            ("image", "driving_audio"),
        ],
    )
    def test_purpose_must_fit_the_media_type(self, type_, purpose):
        with pytest.raises(ContentValidationError, match="purpose"):
            validate_shape(
                PromptContent(variables=[Variable(name="p", type=type_, purpose=purpose)])
            )

    def test_control_needs_control_type(self):
        with pytest.raises(ContentValidationError, match="controlType"):
            validate_shape(
                PromptContent(variables=[Variable(name="p", type="image", purpose="control")])
            )

    def test_non_media_cannot_carry_media_fields(self):
        with pytest.raises(ContentValidationError, match="cannot carry purpose"):
            validate_shape(PromptContent(variables=[Variable(name="t", purpose="context")]))

    def test_window_only_on_messages(self):
        with pytest.raises(ContentValidationError, match="window"):
            validate_shape(PromptContent(variables=[Variable(name="t", window=3)]))
        validate_shape(PromptContent(variables=[Variable(name="h", type="messages", window=3)]))


class TestDefinitions:
    def seg(self, *definitions, variables=()):
        return PromptContent(
            prompt_type="segmentation", definitions=list(definitions), variables=list(variables)
        )

    def test_needs_at_least_one(self):
        with pytest.raises(SegmentDefinitionError, match="at least one"):
            validate_shape(self.seg())

    def test_at_most_ten(self):
        defs = [Definition(id=f"d{i}", fields=[field("a")]) for i in range(MAX_DEFINITIONS + 1)]
        with pytest.raises(SegmentDefinitionError, match=f"At most {MAX_DEFINITIONS}"):
            validate_shape(self.seg(*defs))

    def test_fields_or_binding(self):
        with pytest.raises(SegmentDefinitionError, match="needs fields or a schemaBinding"):
            validate_shape(self.seg(Definition(id="d")))
        with pytest.raises(SegmentDefinitionError, match="guides no field"):
            validate_shape(self.seg(Definition(id="d", schema_binding={"namespace": "n"})))
        with pytest.raises(SegmentDefinitionError, match="no schemaBinding"):
            validate_shape(
                self.seg(Definition(id="d", fields=[field("a")], field_guidance={"a": "x"}))
            )

    def test_field_rules(self):
        with pytest.raises(SegmentDefinitionError, match="description is required"):
            validate_shape(self.seg(Definition(id="d", fields=[{"name": "a", "type": "string"}])))
        with pytest.raises(SegmentDefinitionError, match="type 'blob'"):
            validate_shape(self.seg(Definition(id="d", fields=[field("a", "blob")])))
        with pytest.raises(SegmentDefinitionError, match="enum must be"):
            validate_shape(self.seg(Definition(id="d", fields=[field("a", enum=[])])))

    def test_field_order_survives(self):
        d = Definition(id="d", fields=[field("c"), field("a"), field("b")])
        assert list(d.fields) == ["c", "a", "b"]
        dumped = d.model_dump()
        assert dumped["field_order"] == ["c", "a", "b"]
        assert list(
            Definition.model_validate(
                {**dumped, "fields": dict(reversed(list(dumped["fields"].items())))}
            ).fields
        ) == ["c", "a", "b"]

    def test_reference_images(self):
        ref = Variable(name="face", type="image", purpose="reference")
        validate_shape(
            self.seg(
                Definition(
                    id="d",
                    description="find <@face>",
                    reference_images=["face"],
                    fields=[field("a")],
                ),
                variables=[ref],
            )
        )
        with pytest.raises(SegmentDefinitionError, match="not declared"):
            validate_shape(
                self.seg(Definition(id="d", reference_images=["nope"], fields=[field("a")]))
            )
        with pytest.raises(SegmentDefinitionError, match="purpose reference"):
            validate_shape(
                self.seg(
                    Definition(id="d", reference_images=["face"], fields=[field("a")]),
                    variables=[Variable(name="face", type="image")],
                )
            )
        with pytest.raises(SegmentDefinitionError, match="does not list it"):
            validate_shape(
                self.seg(
                    Definition(id="d", description="<@face>", fields=[field("a")]), variables=[ref]
                )
            )
        with pytest.raises(SegmentDefinitionError, match="at most 4"):
            validate_shape(
                self.seg(
                    Definition(
                        id="d", reference_images=["a", "b", "c", "d", "e"], fields=[field("a")]
                    )
                )
            )

    def test_cost_gate(self):
        defs = [Definition(id=f"d{i}", fields=[field("a")]) for i in range(3)]
        apply_cost_gate(self.seg(*defs), threshold=3)
        with pytest.raises(CostGateError) as caught:
            apply_cost_gate(self.seg(*defs), threshold=2)
        assert caught.value.pass_count == 3 and caught.value.threshold == 2


class TestReported:
    def test_undeclared_variable_and_detection(self):
        report = validate_content(
            PromptContent(body="{{a}} {{media b}}", variables=[Variable(name="a")])
        )
        assert not report.valid
        assert [i.name for i in report.detected_variables] == ["a", "b"]
        assert report.detected_variables[1].declared is False

    def test_output_schema_token_needs_output(self):
        report = validate_content(PromptContent(body="{{outputSchema}}"))
        assert any("needs an output schema" in e.message for e in report.errors)

    def test_too_many_cache_markers_is_a_warning(self):
        report = validate_content(PromptContent(body="{{cache}}" * 5))
        assert report.valid and "markers" in report.warnings[0].message

    def test_output_schema_at_most_once(self):
        report = validate_content(
            PromptContent(
                body="{{outputSchema}}{{outputSchema}}",
                produces="json",
                output=Output(json_schema={}),
            )
        )
        assert any("at most once" in e.message for e in report.errors)

    def test_library_variable_needs_its_flag(self):
        content = PromptContent(body="{{voice v}}", variables=[Variable(name="v", type="voice")])
        assert not validate_content(content).valid
        assert not validate_content(content, flag_enabled=lambda f: False).valid
        assert validate_content(content, flag_enabled=lambda f: f == "voice_library").valid

    def test_definition_description_variables(self):
        content = PromptContent(
            prompt_type="segmentation",
            definitions=[Definition(id="d", description="Find {{topic}}", fields=[field("a")])],
        )
        report = validate_content(content)
        assert not report.valid and report.errors[0].definition_id == "d"

    def test_transcript_instructions_validated_as_instructions(self):
        content = PromptContent(
            prompt_type="segmentation",
            time_source="transcript_cues",
            instructions="{{nope}}",
            definitions=[Definition(id="d", fields=[field("a")])],
        )
        assert validate_content(content).errors[0].field == "instructions"


class TestValues:
    def test_required_and_defaults(self):
        vars_ = [Variable(name="a"), Variable(name="b", required=False, default="x")]
        assert validate_and_merge_values(vars_, {"a": "y"}) == {"a": "y", "b": "x"}
        with pytest.raises(SlotValidationError, match="Required variable 'a'"):
            validate_and_merge_values(vars_, {})

    def test_nested_item_declarations_are_skipped(self):
        validate_and_merge_values(
            [Variable(name="s", type="list"), Variable(name="s.f", type="image")], {"s": []}
        )

    @pytest.mark.parametrize(
        ("var", "value", "match"),
        [
            (Variable(name="t"), 1, "must be text"),
            (Variable(name="t", allowed_values=["a"]), "b", "one of"),
            (Variable(name="t", max_length=2), "abc", "at most 2"),
            (Variable(name="n", type="number"), "1", "number"),
            (Variable(name="n", type="number", min=1), 0, ">= 1"),
            (Variable(name="b", type="boolean"), 1, "boolean"),
            (Variable(name="l", type="list"), "x", "list"),
            (Variable(name="o", type="object"), [], "object"),
            (Variable(name="m", type="messages"), [{"role": "bot"}], "role"),
            (Variable(name="i", type="image"), 5, "asset reference"),
            (
                Variable(name="i", type="image", count=MediaCount(min=1, max=2)),
                [{"assetId": "a"}] * 3,
                "takes 1..2",
            ),
            (Variable(name="v", type="voice"), 5, "reference library"),
        ],
    )
    def test_type_violations(self, var, value, match):
        with pytest.raises(SlotValidationError, match=match):
            validate_and_merge_values([var], {var.name: value})

    def test_media_accepts_asset_ref_url_and_lists(self):
        var = Variable(name="i", type="image", count=MediaCount(min=1, max=3))
        validate_and_merge_values([var], {"i": {"assetId": "a"}})
        validate_and_merge_values([var], {"i": "https://x/y.png"})
        validate_and_merge_values([var], {"i": [{"assetId": "a"}, "https://x"]})


class TestNeeds:
    def test_standard_needs(self):
        content = PromptContent(
            body='{{role "system"}}S{{role "user"}}{{media a}} {{media b}}',
            produces="json",
            output=Output(json_schema={}),
            variables=[
                Variable(name="a", type="image", purpose="subject", count=MediaCount(min=1, max=3)),
                Variable(name="b", type="image", purpose="subject"),
                Variable(name="c", type="video"),
                Variable(name="v", type="voice"),
            ],
        )
        needs = derive_needs(content)
        assert [m.value for m in needs.input_modalities] == ["text", "image", "video"]
        assert needs.media_by_purpose == {"subject": 4, "context": 1}
        assert needs.inline_references and needs.json_output and needs.roles
        assert needs.library_kinds == ["voice"] and needs.pass_count == 0

    def test_segmentation_needs(self):
        content = PromptContent(
            prompt_type="segmentation", definitions=[Definition(id="d", fields=[field("a")])] * 2
        )
        needs = derive_needs(content)
        assert needs.segmentation and needs.pass_count == 2 and needs.json_output
        assert [m.value for m in needs.input_modalities] == ["video"]

    def test_empty_prompt_needs_nothing(self):
        assert derive_needs(PromptContent()).input_modalities == []


class TestLabels:
    @pytest.mark.parametrize("ok", ["production", "staging-2", "a_b"])
    def test_valid(self, ok):
        validate_label_name(ok)

    @pytest.mark.parametrize("bad", ["Prod", "1x", "", "a" * 33, "with space"])
    def test_invalid(self, bad):
        with pytest.raises(ContentValidationError):
            validate_label_name(bad)
