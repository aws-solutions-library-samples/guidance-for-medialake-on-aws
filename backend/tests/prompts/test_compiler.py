"""Unit + property tests for the segment template compiler.

Covers single-pass rendering, conditionals/iteration, injection safety, bounds,
segment conditionals, and body validation (undefined/unused slot detection with
line/column).

"""

from __future__ import annotations

import pytest
from domain.compiler import (
    MAX_NESTING_DEPTH,
    MAX_OUTPUT_BYTES,
    MAX_RENDER_ITERATIONS,
    RenderBudget,
    estimate_tokens,
    evaluate_conditional,
    render_segment_body,
    validate_segment_bodies,
)
from domain.errors import (
    ConditionalResolutionError,
    RenderedOutputTooLargeError,
    TemplateSyntaxError,
)
from hypothesis import given
from hypothesis import strategies as st


class TestRender:
    def test_simple_substitution(self):
        assert render_segment_body("Hello {{name}}", {"name": "World"}) == "Hello World"

    def test_empty_and_none_bodies(self):
        assert render_segment_body("", {}) == ""
        assert render_segment_body(None, {}) == ""

    def test_missing_slot_renders_empty(self):
        """A missing slot is not an error at render: declaration validation is."""
        assert render_segment_body("[{{missing}}]", {}) == "[]"

    def test_none_renders_empty(self):
        assert render_segment_body("[{{x}}]", {"x": None}) == "[]"

    def test_booleans_render_lowercase(self):
        assert render_segment_body("{{a}}/{{b}}", {"a": True, "b": False}) == "true/false"

    def test_numbers_render_without_quotes(self):
        assert render_segment_body("{{n}}", {"n": 42}) == "42"

    def test_dotted_path(self):
        assert render_segment_body("{{a.b.c}}", {"a": {"b": {"c": "deep"}}}) == "deep"

    def test_dotted_path_through_a_scalar_is_empty(self):
        assert render_segment_body("[{{a.b}}]", {"a": "scalar"}) == "[]"

    def test_whitespace_inside_tags_tolerated(self):
        assert render_segment_body("{{  name  }}", {"name": "x"}) == "x"


class TestConditionalBlocks:
    def test_if_true_branch(self):
        assert render_segment_body("{{#if on}}yes{{/if}}", {"on": True}) == "yes"

    def test_if_false_branch_omitted(self):
        assert render_segment_body("{{#if on}}yes{{/if}}", {"on": False}) == ""

    def test_else_branch(self):
        template = "{{#if on}}yes{{else}}no{{/if}}"
        assert render_segment_body(template, {"on": False}) == "no"

    def test_empty_string_is_falsy(self):
        assert render_segment_body("{{#if s}}yes{{else}}no{{/if}}", {"s": ""}) == "no"

    def test_empty_list_is_falsy(self):
        assert render_segment_body("{{#if s}}yes{{else}}no{{/if}}", {"s": []}) == "no"

    def test_nested_conditionals(self):
        template = "{{#if a}}{{#if b}}both{{else}}only-a{{/if}}{{/if}}"
        assert render_segment_body(template, {"a": True, "b": True}) == "both"
        assert render_segment_body(template, {"a": True, "b": False}) == "only-a"
        assert render_segment_body(template, {"a": False, "b": True}) == ""


class TestEachBlocks:
    def test_iteration_with_this(self):
        assert render_segment_body("{{#each xs}}[{{this}}]{{/each}}", {"xs": [1, 2]}) == "[1][2]"

    def test_index(self):
        result = render_segment_body(
            "{{#each xs}}{{@index}}:{{this}} {{/each}}", {"xs": ["a", "b"]}
        )
        assert result == "0:a 1:b "

    def test_this_dotted_access(self):
        template = "{{#each rows}}{{this.name}};{{/each}}"
        assert render_segment_body(template, {"rows": [{"name": "a"}, {"name": "b"}]}) == "a;b;"

    def test_non_list_is_skipped(self):
        assert render_segment_body("{{#each xs}}x{{/each}}", {"xs": "not-a-list"}) == ""

    def test_missing_collection_is_skipped(self):
        assert render_segment_body("{{#each xs}}x{{/each}}", {}) == ""

    def test_outer_scope_still_visible_inside_each(self):
        template = "{{#each xs}}{{prefix}}{{this}} {{/each}}"
        assert render_segment_body(template, {"xs": [1], "prefix": "n"}) == "n1 "

    def test_long_lists_render_without_an_item_cap(self):
        """A 1,000-item cap used to refuse any transcript past ~an hour of cues."""
        items = list(range(50_000))
        rendered = render_segment_body("{{#each xs}}x{{/each}}", {"xs": items})
        assert len(rendered) == len(items)

    def test_iteration_budget_bounds_empty_bodies(self):
        """Output cannot bound a body that emits nothing, so work is bounded too."""
        budget = RenderBudget(max_iterations=10)
        with pytest.raises(RenderedOutputTooLargeError, match="iterations"):
            render_segment_body("{{#each xs}}{{/each}}", {"xs": list(range(11))}, budget)

    def test_nested_loops_charge_every_pass(self):
        """Nesting over a top-level slot multiplies; the budget sees the product."""
        template = "{{#each xs}}{{#each xs}}{{/each}}{{/each}}"
        with pytest.raises(RenderedOutputTooLargeError, match="iterations"):
            render_segment_body(template, {"xs": list(range(5))}, RenderBudget(max_iterations=29))
        render_segment_body(template, {"xs": list(range(5))}, RenderBudget(max_iterations=30))

    def test_default_iteration_budget(self):
        assert RenderBudget().max_iterations == MAX_RENDER_ITERATIONS
        with pytest.raises(RenderedOutputTooLargeError, match="iterations"):
            render_segment_body("{{#each xs}}{{/each}}", {"xs": [0] * (MAX_RENDER_ITERATIONS + 1)})


class TestSyntaxErrors:
    def test_unclosed_if_reports_the_opening_position(self):
        with pytest.raises(TemplateSyntaxError, match="line 1, column 1"):
            render_segment_body("{{#if a}}x", {})

    def test_unclosed_each(self):
        with pytest.raises(TemplateSyntaxError, match="Unclosed '#each'"):
            render_segment_body("{{#each xs}}x", {})

    def test_stray_close(self):
        with pytest.raises(TemplateSyntaxError, match="Unexpected"):
            render_segment_body("x{{/if}}", {})

    def test_stray_else(self):
        with pytest.raises(TemplateSyntaxError, match="Unexpected"):
            render_segment_body("x{{else}}y", {})

    def test_empty_tag(self):
        with pytest.raises(TemplateSyntaxError, match="Empty tag"):
            render_segment_body("{{}}", {})

    def test_if_without_a_variable(self):
        with pytest.raises(TemplateSyntaxError, match="'#if' requires"):
            render_segment_body("{{#if}}x{{/if}}", {})

    def test_each_without_a_variable(self):
        with pytest.raises(TemplateSyntaxError, match="'#each' requires"):
            render_segment_body("{{#each}}x{{/each}}", {})

    def test_unknown_block_tag(self):
        with pytest.raises(TemplateSyntaxError, match="Unknown block tag"):
            render_segment_body("{{#unless a}}x{{/unless}}", {})

    def test_line_column_on_a_later_line(self):
        with pytest.raises(TemplateSyntaxError, match="line 3, column 3"):
            render_segment_body("a\nb\n  {{#if x}}y", {})

    def test_nesting_depth_bounded(self):
        template = "{{#if a}}" * (MAX_NESTING_DEPTH + 2) + "x" + "{{/if}}" * (MAX_NESTING_DEPTH + 2)
        with pytest.raises(TemplateSyntaxError, match="nesting"):
            render_segment_body(template, {"a": True})


class TestInjectionSafety:
    """Single-pass rendering is the whole template-injection defense."""

    def test_slot_value_containing_a_tag_is_not_re_parsed(self):
        rendered = render_segment_body("{{payload}}", {"payload": "{{secret}}", "secret": "leaked"})
        assert rendered == "{{secret}}"
        assert "leaked" not in rendered

    def test_slot_value_containing_a_block_is_not_re_parsed(self):
        payload = "{{#each all}}{{this}}{{/each}}"
        rendered = render_segment_body("{{payload}}", {"payload": payload, "all": ["a", "b"]})
        assert rendered == payload

    def test_slot_value_with_an_unclosed_block_does_not_raise(self):
        assert render_segment_body("{{p}}", {"p": "{{#if x}}"}) == "{{#if x}}"

    def test_injected_tag_inside_each_is_not_re_parsed(self):
        rendered = render_segment_body(
            "{{#each xs}}{{this}}{{/each}}", {"xs": ["{{secret}}"], "secret": "leaked"}
        )
        assert rendered == "{{secret}}"


class TestOutputBounds:
    def test_output_byte_limit_enforced(self):
        with pytest.raises(RenderedOutputTooLargeError):
            render_segment_body("{{big}}", {"big": "x" * (MAX_OUTPUT_BYTES + 1)})

    def test_at_the_output_limit_is_allowed(self):
        assert len(render_segment_body("{{big}}", {"big": "x" * MAX_OUTPUT_BYTES})) == (
            MAX_OUTPUT_BYTES
        )

    def test_non_ascii_counted_as_serialized_not_as_characters(self):
        """The compile response escapes non-ASCII (``€`` is ``\\u20ac``, six bytes), and
        that response is what has to fit the transport — so that is what is counted."""
        with pytest.raises(RenderedOutputTooLargeError):
            render_segment_body("{{big}}", {"big": "€" * (MAX_OUTPUT_BYTES // 6 + 1)})
        render_segment_body("{{big}}", {"big": "€" * (MAX_OUTPUT_BYTES // 6)})

    def test_an_oversized_loop_fails_while_rendering(self):
        """Counted as produced: the render stops at the line, not after building it all."""
        budget = RenderBudget(max_output_bytes=100)
        with pytest.raises(RenderedOutputTooLargeError):
            render_segment_body("{{#each xs}}abcdefghij{{/each}}", {"xs": [0] * 10_000}, budget)
        assert budget.output_bytes <= 110

    def test_one_budget_covers_several_segments(self):
        budget = RenderBudget(max_output_bytes=10)
        render_segment_body("{{a}}", {"a": "x" * 6}, budget)
        with pytest.raises(RenderedOutputTooLargeError):
            render_segment_body("{{a}}", {"a": "x" * 6}, budget)


class TestSegmentConditionals:
    def test_absent_conditional_includes_the_segment(self):
        assert evaluate_conditional(None, {}) is True
        assert evaluate_conditional("   ", {}) is True

    def test_truthiness(self):
        assert evaluate_conditional("flag", {"flag": True}) is True
        assert evaluate_conditional("flag", {"flag": ""}) is False
        assert evaluate_conditional("flag", {}) is False

    def test_negation(self):
        assert evaluate_conditional("!flag", {"flag": False}) is True
        assert evaluate_conditional("!flag", {"flag": "x"}) is False

    def test_dotted_path(self):
        assert evaluate_conditional("a.b", {"a": {"b": 1}}) is True

    def test_string_equality(self):
        assert evaluate_conditional("mode == 'fast'", {"mode": "fast"}) is True
        assert evaluate_conditional('mode == "fast"', {"mode": "slow"}) is False

    def test_inequality(self):
        assert evaluate_conditional("mode != 'fast'", {"mode": "slow"}) is True

    def test_numeric_and_boolean_literals(self):
        assert evaluate_conditional("n == 3", {"n": 3}) is True
        assert evaluate_conditional("n == 3.5", {"n": 3.5}) is True
        assert evaluate_conditional("on == true", {"on": True}) is True
        assert evaluate_conditional("x == null", {"x": None}) is True

    def test_malformed_conditional_raises(self):
        with pytest.raises(ConditionalResolutionError):
            evaluate_conditional("!", {})

    def test_no_arbitrary_expression_evaluation(self):
        """The grammar is a path, not code — an expression is treated as a path."""
        assert evaluate_conditional("__import__('os').system", {}) is False


class TestValidateSegmentBodies:
    def test_valid_bodies(self):
        result = validate_segment_bodies({"s1": "Hello {{name}}"}, {"name"})
        assert result.valid
        assert result.errors == []

    def test_undefined_slot_is_an_error(self):
        result = validate_segment_bodies({"s1": "{{ghost}}"}, {"name"})
        assert not result.valid
        assert any("ghost" in e.message for e in result.errors)

    def test_unused_slot_is_a_warning_not_an_error(self):
        result = validate_segment_bodies({"s1": "Hi"}, {"name"})
        assert result.valid
        assert any("name" in w.message for w in result.warnings)

    def test_syntax_error_is_labelled_with_the_segment(self):
        result = validate_segment_bodies({"intro": "{{#if a}}x"}, {"a"})
        assert not result.valid
        assert result.errors[0].segment_id == "intro"
        assert "[intro]" in result.errors[0].message
        assert result.errors[0].line == 1

    def test_slots_referenced_across_segments_count_as_used(self):
        result = validate_segment_bodies({"a": "{{x}}", "b": "{{y}}"}, {"x", "y"})
        assert result.valid
        assert result.warnings == []

    def test_each_and_if_heads_count_as_references(self):
        result = validate_segment_bodies(
            {"s": "{{#if flag}}{{#each rows}}{{this.name}}{{/each}}{{/if}}"}, {"flag", "rows"}
        )
        assert result.valid
        assert result.warnings == []

    def test_empty_bodies_are_skipped(self):
        result = validate_segment_bodies({"s1": "", "s2": None}, set())
        assert result.valid

    def test_result_is_json_serializable(self):
        payload = validate_segment_bodies({"s1": "{{ghost}}"}, set()).to_dict()
        assert payload["valid"] is False
        assert payload["errors"][0]["line"] == 0


class TestEstimateTokens:
    def test_ceiling_division_by_four(self):
        assert estimate_tokens("") == 0
        assert estimate_tokens("abc") == 1
        assert estimate_tokens("abcd") == 1
        assert estimate_tokens("abcde") == 2


class TestProperties:
    @given(st.text(alphabet=st.characters(blacklist_characters="{}"), max_size=200))
    def test_text_without_tags_renders_unchanged(self, text):
        assert render_segment_body(text, {}) == text

    @given(st.text(max_size=200))
    def test_a_substituted_value_is_never_interpreted(self, value):
        """Whatever the payload, the output is exactly the payload."""
        assert render_segment_body("{{v}}", {"v": value}) == value

    @given(st.text(max_size=100))
    def test_rendering_is_deterministic(self, value):
        first = render_segment_body("a{{v}}b", {"v": value})
        assert first == render_segment_body("a{{v}}b", {"v": value})
