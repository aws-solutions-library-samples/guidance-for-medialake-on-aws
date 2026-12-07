"""Renderer tests — prompt content to provider-agnostic IR.

The IR is the entire contract between the Prompt Service and the Models Service,
so these tests assert its shape closely: role coalescing, typed parts, entity
anchors, the two schema-into-prompt render modes, and history policy.

"""

from __future__ import annotations

import json

import pytest
from domain.errors import SlotValidationError
from domain.models import (
    EntityRef,
    HistoryPolicy,
    HistoryPolicyKind,
    InputModality,
    InvocationContext,
    PiiPolicy,
    PromptContent,
    SchemaRef,
    SchemaRenderAs,
    Segment,
    SegmentContentType,
    SegmentRole,
    Slot,
    SlotSourceBinding,
    SlotType,
)
from domain.renderer import render

_SCHEMA = {
    "type": "object",
    "required": ["title"],
    "properties": {
        "title": {"type": "string", "description": "Asset title"},
        "score": {"type": "number"},
        "kind": {"type": "string", "enum": ["ad", "promo"]},
    },
}
# The renderer's key is now `{blockId}/{major}` — V2 dropped the typed sub-collection.
_SCHEMA_KEY = "sch-1/1"


def _ref() -> SchemaRef:
    return SchemaRef(block_id="sch-1", major=1)


def _content(**kw) -> PromptContent:
    base = {"segments": [Segment(segment_id="s1", template_body="Hello")]}
    base.update(kw)
    return PromptContent(**base)


class TestBasicIr:
    def test_single_text_segment(self):
        outcome = render(_content())
        assert len(outcome.ir.messages) == 1
        message = outcome.ir.messages[0]
        assert message.role == SegmentRole.USER
        assert [p.text for p in message.parts] == ["Hello"]
        assert message.parts[0].type == SegmentContentType.TEXT

    def test_slot_values_are_rendered_into_the_body(self):
        content = _content(
            segments=[Segment(segment_id="s1", template_body="Hi {{name}}")],
            slots=[Slot(name="name")],
        )
        outcome = render(content, slot_values={"name": "Ada"})
        assert outcome.ir.messages[0].parts[0].text == "Hi Ada"

    def test_segments_render_in_declared_order_not_list_order(self):
        content = _content(
            segments=[
                Segment(segment_id="second", template_body="B", order=2),
                Segment(segment_id="first", template_body="A", order=1),
            ]
        )
        outcome = render(content)
        assert [p.text for p in outcome.ir.messages[0].parts] == ["A", "B"]
        assert outcome.included_segment_ids == ["first", "second"]

    def test_blank_text_segment_emits_no_part(self):
        content = _content(
            segments=[
                Segment(segment_id="s1", template_body="{{missing}}"),
                Segment(segment_id="s2", template_body="kept"),
            ],
            slots=[Slot(name="missing")],
        )
        outcome = render(content)
        assert [p.text for p in outcome.ir.messages[0].parts] == ["kept"]

    def test_estimated_tokens_counts_text(self):
        outcome = render(_content(segments=[Segment(segment_id="s", template_body="abcdefgh")]))
        assert outcome.ir.estimated_tokens == 2

    def test_cacheable_flag_carried_onto_parts(self):
        """The Models Service turns this into a Bedrock ``cachePoint``."""
        content = _content(segments=[Segment(segment_id="s", template_body="x", cacheable=True)])
        assert render(content).ir.messages[0].parts[0].cacheable is True


class TestRoleHandling:
    def test_adjacent_same_role_segments_coalesce(self):
        """Destinations reject consecutive same-role turns."""
        content = _content(
            segments=[
                Segment(segment_id="a", role=SegmentRole.USER, template_body="one"),
                Segment(segment_id="b", role=SegmentRole.USER, template_body="two", order=1),
            ]
        )
        outcome = render(content)
        assert len(outcome.ir.messages) == 1
        assert [p.text for p in outcome.ir.messages[0].parts] == ["one", "two"]

    def test_distinct_roles_stay_separate_messages(self):
        content = _content(
            segments=[
                Segment(segment_id="sys", role=SegmentRole.SYSTEM, template_body="rules"),
                Segment(segment_id="usr", role=SegmentRole.USER, template_body="ask", order=1),
            ]
        )
        outcome = render(content)
        assert [m.role for m in outcome.ir.messages] == [SegmentRole.SYSTEM, SegmentRole.USER]

    def test_role_none_is_preserved_not_defaulted(self):
        """fal.ai and Pegasus have no role concept; ``none`` must survive to the IR."""
        content = _content(
            segments=[Segment(segment_id="s", role=SegmentRole.NONE, template_body="do it")]
        )
        assert render(content).ir.messages[0].role == SegmentRole.NONE

    def test_a_role_returning_later_opens_a_new_message(self):
        content = _content(
            segments=[
                Segment(segment_id="a", role=SegmentRole.USER, template_body="q1"),
                Segment(segment_id="b", role=SegmentRole.ASSISTANT, template_body="a1", order=1),
                Segment(segment_id="c", role=SegmentRole.USER, template_body="q2", order=2),
            ]
        )
        outcome = render(content)
        assert [m.role for m in outcome.ir.messages] == [
            SegmentRole.USER,
            SegmentRole.ASSISTANT,
            SegmentRole.USER,
        ]


class TestConditionals:
    def test_segment_excluded_when_conditional_is_false(self):
        content = _content(
            segments=[
                Segment(segment_id="always", template_body="base"),
                Segment(segment_id="extra", template_body="detail", order=1, conditional="verbose"),
            ],
            slots=[Slot(name="verbose", type=SlotType.BOOLEAN, default=False)],
        )
        outcome = render(content)
        assert [p.text for p in outcome.ir.messages[0].parts] == ["base"]
        assert outcome.skipped_segment_ids == ["extra"]

    def test_segment_included_when_conditional_is_true(self):
        content = _content(
            segments=[Segment(segment_id="extra", template_body="detail", conditional="verbose")],
            slots=[Slot(name="verbose", type=SlotType.BOOLEAN, default=True)],
        )
        outcome = render(content)
        assert outcome.included_segment_ids == ["extra"]
        assert outcome.skipped_segment_ids == []

    def test_comparison_conditional(self):
        content = _content(
            segments=[
                Segment(segment_id="fast", template_body="be brief", conditional="mode == 'fast'")
            ],
            slots=[Slot(name="mode")],
        )
        assert render(content, slot_values={"mode": "fast"}).included_segment_ids == ["fast"]
        assert render(content, slot_values={"mode": "slow"}).skipped_segment_ids == ["fast"]


class TestSlotPolicies:
    def test_redacted_slots_reported(self):
        content = _content(
            segments=[Segment(segment_id="s", template_body="{{note}}")],
            slots=[Slot(name="note", pii_policy=PiiPolicy.REDACT)],
        )
        outcome = render(content, slot_values={"note": "call 555-123-4567"})
        assert outcome.redacted_slots == ["note"]
        assert "555-123-4567" not in outcome.ir.messages[0].parts[0].text

    def test_rejected_pii_stops_the_render(self):
        content = _content(
            segments=[Segment(segment_id="s", template_body="{{note}}")],
            slots=[Slot(name="note", pii_policy=PiiPolicy.REJECT)],
        )
        with pytest.raises(SlotValidationError):
            render(content, slot_values={"note": "SSN 123-45-6789"})

    def test_static_slot_value_cannot_be_overridden_by_the_caller(self):
        """A static slot is authored configuration, not caller input."""
        content = _content(
            segments=[Segment(segment_id="s", template_body="{{tone}}")],
            slots=[Slot(name="tone", source_binding=SlotSourceBinding.STATIC, default="formal")],
        )
        outcome = render(content, slot_values={"tone": "rude"})
        assert outcome.ir.messages[0].parts[0].text == "formal"

    def test_missing_required_slot_raises(self):
        content = _content(
            segments=[Segment(segment_id="s", template_body="{{x}}")],
            slots=[Slot(name="x", required=True)],
        )
        with pytest.raises(SlotValidationError):
            render(content)


class TestMediaParts:
    def test_media_url_becomes_a_typed_part(self):
        content = _content(
            segments=[
                Segment(
                    segment_id="v",
                    content_type=SegmentContentType.VIDEO_REF,
                    media_url="s3://bucket/a.mp4",
                )
            ]
        )
        part = render(content).ir.messages[0].parts[0]
        assert part.type == SegmentContentType.VIDEO_REF
        assert part.media_url == "s3://bucket/a.mp4"
        assert part.media_type == "video"
        # Provider shapes must not appear in the IR.
        assert part.model_dump().keys() >= {"media_url", "media_type"}
        assert "source" not in part.model_dump()

    def test_media_url_may_come_from_a_slot(self):
        content = _content(
            segments=[
                Segment(
                    segment_id="i",
                    content_type=SegmentContentType.IMAGE_REF,
                    template_body="{{url}}",
                )
            ],
            slots=[Slot(name="url")],
        )
        part = render(content, slot_values={"url": "https://x/a.png"}).ir.messages[0].parts[0]
        assert part.media_url == "https://x/a.png"
        assert part.media_type == "image"

    def test_media_url_field_is_itself_a_template(self):
        """``"mediaUrl": "{{image_url}}"`` — the review-system-prompt's authoring.

        Regression: ``media_url`` used to be copied verbatim, so this shape put the
        literal string ``{{image_url}}`` on the wire as the image URL and the model
        never saw the frame, while the ``templateBody`` form of the same prompt
        rendered fine. Both authoring conventions must produce the same part.
        """
        content = _content(
            segments=[
                Segment(
                    segment_id="frame",
                    content_type=SegmentContentType.IMAGE_REF,
                    media_url="{{image_url}}",
                    template_body="",
                )
            ],
            slots=[Slot(name="image_url")],
        )
        part = render(content, slot_values={"image_url": "s3://b/frame.png"}).ir.messages[0]
        assert part.parts[0].media_url == "s3://b/frame.png"
        assert "{{" not in part.parts[0].media_url

    def test_literal_media_url_is_unchanged_by_rendering(self):
        content = _content(
            segments=[
                Segment(
                    segment_id="v",
                    content_type=SegmentContentType.VIDEO_REF,
                    media_url="s3://bucket/{{not_a_slot",  # no closing braces: plain text
                )
            ]
        )
        assert render(content).ir.messages[0].parts[0].media_url == "s3://bucket/{{not_a_slot"

    def test_unresolvable_media_segment_emits_no_part(self):
        content = _content(
            segments=[
                Segment(
                    segment_id="i",
                    content_type=SegmentContentType.AUDIO_REF,
                    template_body="{{url}}",
                ),
                Segment(segment_id="t", template_body="fallback", order=1),
            ],
            slots=[Slot(name="url")],
        )
        outcome = render(content)
        assert [p.type for p in outcome.ir.messages[0].parts] == [SegmentContentType.TEXT]

    def test_inline_json_schema_part(self):
        content = _content(
            segments=[
                Segment(
                    segment_id="j",
                    content_type=SegmentContentType.JSON_SCHEMA,
                    json_schema=_SCHEMA,
                )
            ]
        )
        part = render(content).ir.messages[0].parts[0]
        assert part.type == SegmentContentType.JSON_SCHEMA
        assert part.json_schema == _SCHEMA


class TestEntityAnchors:
    def _content_with_anchors(self, refs: list[EntityRef], body: str = "") -> PromptContent:
        return _content(
            segments=[
                Segment(
                    segment_id="e",
                    content_type=SegmentContentType.ENTITY_REF,
                    entity_refs=refs,
                    template_body=body,
                )
            ]
        )

    def test_anchor_becomes_a_part_and_a_top_level_anchor(self):
        content = self._content_with_anchors(
            [EntityRef(name="alice", media_url="s3://b/alice.png")]
        )
        outcome = render(content)
        part = outcome.ir.messages[0].parts[0]
        assert part.type == SegmentContentType.ENTITY_REF
        assert part.entity_name == "alice"
        assert part.media_url == "s3://b/alice.png"
        assert [a.name for a in outcome.ir.entity_anchors] == ["alice"]

    def test_co_presence_emits_both_anchors(self):
        content = self._content_with_anchors(
            [EntityRef(name="alice"), EntityRef(name="bob")],
            body="Is <@alice> in frame with <@bob>?",
        )
        outcome = render(content)
        assert [a.name for a in outcome.ir.entity_anchors] == ["alice", "bob"]
        assert outcome.ir.messages[0].parts[-1].text == "Is <@alice> in frame with <@bob>?"

    def test_an_anchor_used_in_two_segments_is_listed_once(self):
        alice = EntityRef(name="alice", media_url="s3://b/a.png")
        content = _content(
            segments=[
                Segment(
                    segment_id="e1",
                    content_type=SegmentContentType.ENTITY_REF,
                    entity_refs=[alice],
                ),
                Segment(
                    segment_id="e2",
                    content_type=SegmentContentType.ENTITY_REF,
                    entity_refs=[alice],
                    order=1,
                ),
            ]
        )
        assert [a.name for a in render(content).ir.entity_anchors] == ["alice"]

    def test_entity_description_rides_on_the_part(self):
        content = self._content_with_anchors(
            [EntityRef(name="alice", description="the presenter", media_type=InputModality.IMAGE)]
        )
        part = render(content).ir.messages[0].parts[0]
        assert part.text == "the presenter"
        assert part.media_type == "image"


class TestSchemaRefRendering:
    def _content_with_schema_ref(self, render_as: SchemaRenderAs, body: str = "") -> PromptContent:
        return _content(
            segments=[
                Segment(
                    segment_id="sr",
                    content_type=SegmentContentType.SCHEMA_REF,
                    schema_ref=_ref(),
                    render_as=render_as,
                    template_body=body,
                )
            ]
        )

    def test_verbatim_emits_the_schema_as_json_text(self):
        content = self._content_with_schema_ref(SchemaRenderAs.JSON_SCHEMA_VERBATIM)
        outcome = render(content, resolved_schemas={_SCHEMA_KEY: _SCHEMA})
        text = outcome.ir.messages[0].parts[0].text
        assert json.loads(text) == _SCHEMA

    def test_natural_language_summary_describes_the_fields(self):
        content = self._content_with_schema_ref(SchemaRenderAs.NATURAL_LANGUAGE_SUMMARY)
        text = render(content, resolved_schemas={_SCHEMA_KEY: _SCHEMA}).ir.messages[0].parts[0].text
        assert "title (string, required): Asset title" in text
        assert "score (number, optional)" in text
        assert "One of: ad, promo." in text
        assert '"type"' not in text

    def test_example_instance_is_valid_json_matching_the_shape(self):
        content = self._content_with_schema_ref(SchemaRenderAs.EXAMPLE_INSTANCE)
        text = render(content, resolved_schemas={_SCHEMA_KEY: _SCHEMA}).ir.messages[0].parts[0].text
        example = json.loads(text)
        assert set(example) == {"title", "score", "kind"}
        assert example["score"] == 0.0
        assert example["kind"] == "ad"

    def test_prose_prefix_precedes_the_rendered_schema(self):
        content = self._content_with_schema_ref(
            SchemaRenderAs.JSON_SCHEMA_VERBATIM, body="Return this shape:"
        )
        text = render(content, resolved_schemas={_SCHEMA_KEY: _SCHEMA}).ir.messages[0].parts[0].text
        assert text.startswith("Return this shape:")

    def test_unresolved_schema_falls_back_to_the_prose_only(self):
        """The renderer stays pure; the service decides if this is fatal."""
        content = self._content_with_schema_ref(
            SchemaRenderAs.JSON_SCHEMA_VERBATIM, body="Return the asset shape."
        )
        outcome = render(content, resolved_schemas={})
        assert outcome.ir.messages[0].parts[0].text == "Return the asset shape."

    def test_unresolved_schema_with_no_prose_emits_nothing(self):
        content = self._content_with_schema_ref(SchemaRenderAs.JSON_SCHEMA_VERBATIM)
        assert render(content, resolved_schemas={}).ir.messages == []


class TestHistoryPolicy:
    _HISTORY = [
        {"role": "user", "text": "q1"},
        {"role": "assistant", "text": "a1"},
        {"role": "user", "text": "q2"},
    ]

    def _history_content(self, kind: HistoryPolicyKind, window: int | None = None) -> PromptContent:
        return _content(
            segments=[
                Segment(segment_id="sys", role=SegmentRole.SYSTEM, template_body="rules"),
                Segment(segment_id="now", role=SegmentRole.USER, template_body="q3", order=1),
            ],
            invocation_context=InvocationContext(
                history_policy=HistoryPolicy(kind=kind, window=window)
            ),
        )

    def _texts(self, content, history):
        outcome = render(content, history=history)
        return [p.text for m in outcome.ir.messages for p in m.parts]

    def test_none_drops_history(self):
        assert self._texts(self._history_content(HistoryPolicyKind.NONE), self._HISTORY) == [
            "rules",
            "q3",
        ]

    def test_full_includes_every_turn(self):
        assert self._texts(self._history_content(HistoryPolicyKind.FULL), self._HISTORY) == [
            "rules",
            "q1",
            "a1",
            "q2",
            "q3",
        ]

    def test_history_is_inserted_after_leading_system_messages(self):
        outcome = render(self._history_content(HistoryPolicyKind.FULL), history=self._HISTORY)
        assert outcome.ir.messages[0].role == SegmentRole.SYSTEM
        assert outcome.ir.messages[1].parts[0].text == "q1"

    def test_windowed_keeps_the_most_recent_n(self):
        content = self._history_content(HistoryPolicyKind.WINDOWED, window=2)
        assert self._texts(content, self._HISTORY) == ["rules", "a1", "q2", "q3"]

    def test_zero_window_keeps_nothing(self):
        content = self._history_content(HistoryPolicyKind.WINDOWED, window=0)
        assert self._texts(content, self._HISTORY) == ["rules", "q3"]

    def test_window_larger_than_history_is_fine(self):
        content = self._history_content(HistoryPolicyKind.WINDOWED, window=99)
        assert self._texts(content, self._HISTORY) == ["rules", "q1", "a1", "q2", "q3"]

    def test_summarized_uses_a_caller_supplied_summary(self):
        """The Prompt Service must never make a model call to summarize."""
        history = [*self._HISTORY, {"role": "summary", "text": "they discussed q1 and q2"}]
        content = self._history_content(HistoryPolicyKind.SUMMARIZED)
        assert self._texts(content, history) == ["rules", "they discussed q1 and q2", "q3"]

    def test_summarized_without_a_summary_passes_history_through(self):
        content = self._history_content(HistoryPolicyKind.SUMMARIZED)
        assert self._texts(content, self._HISTORY) == ["rules", "q1", "a1", "q2", "q3"]

    def test_content_key_is_accepted_as_well_as_text(self):
        content = self._history_content(HistoryPolicyKind.FULL)
        assert self._texts(content, [{"role": "user", "content": "q1"}]) == ["rules", "q1", "q3"]

    def test_blank_turn_is_dropped(self):
        content = self._history_content(HistoryPolicyKind.FULL)
        assert self._texts(content, [{"role": "user", "text": "  "}]) == ["rules", "q3"]

    def test_unknown_role_falls_back_to_user(self):
        content = self._history_content(HistoryPolicyKind.FULL)
        outcome = render(content, history=[{"role": "moderator", "text": "hi"}])
        assert outcome.ir.messages[1].role == SegmentRole.USER


class TestPurity:
    def test_same_inputs_give_the_same_ir(self):
        content = _content(
            segments=[Segment(segment_id="s", template_body="Hi {{name}}")],
            slots=[Slot(name="name")],
        )
        first = render(content, slot_values={"name": "Ada"}).ir.model_dump()
        second = render(content, slot_values={"name": "Ada"}).ir.model_dump()
        assert first == second

    def test_render_does_not_mutate_the_content(self):
        content = _content(
            segments=[Segment(segment_id="s", template_body="Hi {{name}}")],
            slots=[Slot(name="name")],
        )
        before = content.model_dump()
        render(content, slot_values={"name": "Ada"})
        assert content.model_dump() == before


class TestOutputContractSegment:
    """``content_type: output_contract`` renders the prompt's OWN contract as text."""

    def _content(self, render_as=None, contract=None):
        from domain.models import OutputContract

        return _content(
            segments=[
                Segment(segment_id="ask", template_body="Answer as JSON."),
                Segment(
                    segment_id="shape",
                    content_type=SegmentContentType.OUTPUT_CONTRACT,
                    render_as=render_as,
                    template_body="Conform to:",
                ),
            ],
            output_contract=contract
            if contract is not None
            else OutputContract(
                json_schema={
                    "type": "object",
                    "required": ["speakers"],
                    "properties": {"speakers": {"type": "array", "items": {"type": "string"}}},
                }
            ),
        )

    def test_inline_schema_is_rendered_verbatim_after_the_prefix(self):
        texts = [p.text for m in render(self._content()).ir.messages for p in m.parts]
        shape = texts[-1]
        assert shape.startswith("Conform to:\n")
        assert '"speakers"' in shape and '"type": "object"' in shape

    def test_example_instance_and_summary_forms(self):
        from domain.models import SchemaRenderAs

        example = (
            render(self._content(SchemaRenderAs.EXAMPLE_INSTANCE)).ir.messages[-1].parts[-1].text
        )
        assert '"speakers": [' in example and '"type"' not in example.split("\n", 1)[1]
        prose = (
            render(self._content(SchemaRenderAs.NATURAL_LANGUAGE_SUMMARY))
            .ir.messages[-1]
            .parts[-1]
            .text
        )
        assert "speakers" in prose and "{" not in prose

    def test_schema_ref_contract_uses_the_resolved_schema(self):
        from domain.models import OutputContract, SchemaRef

        content = self._content(
            contract=OutputContract(schema_ref=SchemaRef(block_id="B", major=2))
        )
        out = render(content, resolved_schemas={"B/2": {"type": "object", "properties": {"x": {}}}})
        assert '"x"' in out.ir.messages[-1].parts[-1].text

    def test_unresolved_schema_ref_leaves_only_the_prefix(self):
        from domain.models import OutputContract, SchemaRef

        content = self._content(
            contract=OutputContract(schema_ref=SchemaRef(block_id="B", major=2))
        )
        assert render(content).ir.messages[-1].parts[-1].text == "Conform to:"


class TestRenderBounds:
    """The size bound covers the prompt, because the compile response carries it whole."""

    def test_a_long_list_slot_renders_every_item(self):
        """A 1,000-item ``#each`` cap used to refuse a transcript past ~an hour of cues."""
        cues = [{"speaker": f"speaker_{i % 3}", "text": f"line {i}"} for i in range(20_000)]
        content = _content(
            segments=[
                Segment(
                    segment_id="s1",
                    template_body="{{#each cues}}{{this.speaker}}: {{this.text}}\n{{/each}}",
                )
            ],
            slots=[Slot(name="cues", type=SlotType.ARRAY)],
        )
        text = render(content, slot_values={"cues": cues}).ir.messages[0].parts[0].text
        assert text.count("\n") == 20_000
        assert text.endswith("speaker_1: line 19999\n")

    def test_segments_share_one_output_budget(self):
        from domain.compiler import MAX_OUTPUT_BYTES
        from domain.errors import RenderedOutputTooLargeError

        half = "x" * (MAX_OUTPUT_BYTES // 2 + 1)
        content = _content(
            segments=[
                Segment(segment_id="a", template_body="{{v}}", order=0),
                Segment(segment_id="b", template_body="{{v}}", order=1),
            ],
            slots=[Slot(name="v")],
        )
        # Either segment alone fits; the prompt they make together does not.
        with pytest.raises(RenderedOutputTooLargeError):
            render(content, slot_values={"v": half})
