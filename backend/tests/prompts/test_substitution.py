"""Template-variable substitution tests — import-time structural rewrites.

A template variable does not inject a value into a rendered body: it rewrites a
*structural field* of the prompt before rendering ever happens. These tests pin
that distinction, and pin that a pointer which addresses nothing is an error
rather than a silent no-op — a silently-ignored pointer publishes a prompt the
author believes is parameterized.

"""

from __future__ import annotations

import pytest
from domain.errors import VariableSystemOverlapError
from domain.models import (
    InvocationContext,
    OutputContract,
    PromptContent,
    SchemaRef,
    Segment,
    SegmentRole,
    Slot,
    TemplateVariable,
)
from domain.substitution import apply_template_variables


def _content(**kw) -> PromptContent:
    base = {"segments": [Segment(segment_id="s1", template_body="original")]}
    base.update(kw)
    return PromptContent(**base)


class TestSegmentPointers:
    def test_rewrites_a_segment_body(self):
        content = _content(
            template_variables=[
                TemplateVariable(
                    name="body", substitute_into="segments[0].template_body", value="replaced"
                )
            ]
        )
        result = apply_template_variables(content)
        assert result.segments[0].template_body == "replaced"

    def test_rewrites_a_segment_role(self):
        content = _content(
            template_variables=[
                TemplateVariable(name="r", substitute_into="segments[0].role", value="system")
            ]
        )
        assert apply_template_variables(content).segments[0].role == SegmentRole.SYSTEM

    def test_targets_the_indexed_segment_only(self):
        content = _content(
            segments=[
                Segment(segment_id="a", template_body="keep"),
                Segment(segment_id="b", template_body="change"),
            ],
            template_variables=[
                TemplateVariable(
                    name="body", substitute_into="segments[1].template_body", value="changed"
                )
            ],
        )
        result = apply_template_variables(content)
        assert [s.template_body for s in result.segments] == ["keep", "changed"]

    def test_out_of_range_index_rejected(self):
        content = _content(
            template_variables=[
                TemplateVariable(name="v", substitute_into="segments[7].template_body", value="x")
            ]
        )
        with pytest.raises(VariableSystemOverlapError, match=r"segments\[7\]"):
            apply_template_variables(content)

    def test_replacing_a_whole_segment_is_allowed(self):
        content = _content(
            template_variables=[
                TemplateVariable(
                    name="seg",
                    substitute_into="segments[0]",
                    value={"segment_id": "new", "template_body": "fresh"},
                )
            ]
        )
        result = apply_template_variables(content)
        assert result.segments[0].segment_id == "new"
        assert result.segments[0].template_body == "fresh"


class TestOtherPointerTargets:
    def test_rewrites_a_pinned_block_id(self):
        content = _content(
            output_contract=OutputContract(schema_ref=SchemaRef(block_id="placeholder", major=1)),
            template_variables=[
                TemplateVariable(
                    name="schema",
                    substitute_into="output_contract.schema_ref.block_id",
                    value="sch-real",
                )
            ],
        )
        result = apply_template_variables(content)
        assert result.output_contract.schema_ref.block_id == "sch-real"

    def test_binds_a_tenant_local_guardrail(self):
        content = _content(
            invocation_context=InvocationContext(guardrail_ref="$tenant_guardrail"),
            template_variables=[
                TemplateVariable(
                    name="guard",
                    substitute_into="invocation_context.guardrail_ref",
                    value="gr-abc123",
                )
            ],
        )
        result = apply_template_variables(content)
        assert result.invocation_context.guardrail_ref == "gr-abc123"

    def test_metadata_pointer_creates_the_key(self):
        """``metadata`` is an open bag with no declared keys."""
        content = _content(
            template_variables=[
                TemplateVariable(
                    name="cap", substitute_into="metadata.recommended_max_tokens", value=2048
                )
            ]
        )
        assert apply_template_variables(content).metadata["recommended_max_tokens"] == 2048

    def test_nested_metadata_pointer_needs_the_parent_to_exist(self):
        """Only the terminal key is created; an unknown parent is still a typo."""
        content = _content(
            metadata={"tuning": {}},
            template_variables=[
                TemplateVariable(name="t", substitute_into="metadata.tuning.temperature", value=0.2)
            ],
        )
        assert apply_template_variables(content).metadata["tuning"]["temperature"] == 0.2

    def test_missing_metadata_parent_rejected(self):
        content = _content(
            template_variables=[
                TemplateVariable(name="t", substitute_into="metadata.tuning.temperature", value=0.2)
            ]
        )
        with pytest.raises(VariableSystemOverlapError, match="tuning"):
            apply_template_variables(content)

    def test_unknown_structural_field_rejected(self):
        """Outside ``metadata`` the key set is fixed, so an unknown key is a typo."""
        content = _content(
            template_variables=[
                TemplateVariable(name="v", substitute_into="segments[0].tempalte_body", value="x")
            ]
        )
        with pytest.raises(VariableSystemOverlapError, match="not a field of this prompt"):
            apply_template_variables(content)

    def test_pointer_through_a_null_parent_rejected(self):
        content = _content(
            template_variables=[
                TemplateVariable(
                    name="v", substitute_into="output_contract.enforcement_mode", value="x"
                )
            ]
        )
        with pytest.raises(VariableSystemOverlapError):
            apply_template_variables(content)


class TestBindingSemantics:
    def test_unbound_variable_leaves_the_structure_alone(self):
        """The binding gate decides whether unbound is fatal; substitution does not."""
        content = _content(
            template_variables=[
                TemplateVariable(name="body", substitute_into="segments[0].template_body")
            ]
        )
        assert apply_template_variables(content).segments[0].template_body == "original"

    def test_no_variables_returns_the_same_object(self):
        content = _content()
        assert apply_template_variables(content) is content

    def test_several_variables_all_applied(self):
        content = _content(
            segments=[Segment(segment_id="a", template_body="x"), Segment(segment_id="b")],
            template_variables=[
                TemplateVariable(
                    name="one", substitute_into="segments[0].template_body", value="1"
                ),
                TemplateVariable(
                    name="two", substitute_into="segments[1].template_body", value="2"
                ),
            ],
        )
        result = apply_template_variables(content)
        assert [s.template_body for s in result.segments] == ["1", "2"]

    def test_result_is_revalidated_so_a_bad_value_is_caught(self):
        content = _content(
            template_variables=[
                TemplateVariable(name="r", substitute_into="segments[0].role", value="moderator")
            ]
        )
        with pytest.raises(Exception):  # noqa: B017 — pydantic ValidationError
            apply_template_variables(content)

    def test_substitution_does_not_mutate_the_input(self):
        content = _content(
            template_variables=[
                TemplateVariable(
                    name="body", substitute_into="segments[0].template_body", value="replaced"
                )
            ]
        )
        apply_template_variables(content)
        assert content.segments[0].template_body == "original"

    def test_slots_survive_substitution_untouched(self):
        """The two systems are independent: rewriting structure keeps slots intact."""
        content = _content(
            segments=[Segment(segment_id="s", template_body="Hi {{name}}")],
            slots=[Slot(name="name", description="who to greet")],
            template_variables=[
                TemplateVariable(
                    name="greeting",
                    substitute_into="segments[0].template_body",
                    value="Hello {{name}}",
                )
            ],
        )
        result = apply_template_variables(content)
        assert result.segments[0].template_body == "Hello {{name}}"
        assert [s.name for s in result.slots] == ["name"]
        assert result.slots[0].description == "who to greet"
