"""Unit + property tests for the v3 body compiler.

Covers single-pass rendering, the extended grammar (``role``, ``media``, ``voice``,
``outputSchema``, ``cache``, list iteration), the reserved partial, injection
safety, the render budgets, detection and declaration validation.

"""

from __future__ import annotations

import pytest
from domain.compiler import (
    MAX_NESTING_DEPTH,
    MAX_OUTPUT_BYTES,
    MAX_RENDER_ITERATIONS,
    RenderBudget,
    count_constructs,
    detect_variables,
    estimate_tokens,
    render_body,
    render_text,
    validate_body,
)
from domain.errors import (
    PartialNotAvailableError,
    RenderedOutputTooLargeError,
    TemplateSyntaxError,
)
from hypothesis import given
from hypothesis import strategies as st


def kinds(pieces):
    return [p.kind for p in pieces]


class TestText:
    def test_simple_substitution(self):
        assert render_text("Hello {{name}}", {"name": "World"}) == "Hello World"

    def test_empty_and_none_bodies(self):
        assert render_body("", {}) == []
        assert render_body(None, {}) == []

    def test_missing_renders_empty(self):
        assert render_text("[{{missing}}]", {}) == "[]"

    def test_booleans_and_numbers(self):
        assert render_text("{{a}}/{{b}}/{{n}}", {"a": True, "b": False, "n": 42}) == "true/false/42"

    def test_dotted_path(self):
        assert render_text("{{a.b.c}}", {"a": {"b": {"c": "deep"}}}) == "deep"

    def test_objects_render_as_json(self):
        assert render_text("{{o}}", {"o": {"k": 1}}) == '{"k": 1}'


class TestBlocks:
    def test_if_else(self):
        t = "{{#if on}}yes{{else}}no{{/if}}"
        assert render_text(t, {"on": True}) == "yes"
        assert render_text(t, {"on": ""}) == "no"

    def test_each_over_list_with_index_and_this(self):
        t = "{{#each xs}}{{@index}}:{{this}};{{/each}}"
        assert render_text(t, {"xs": ["a", "b"]}) == "0:a;1:b;"

    def test_each_over_object_iterates_items(self):
        t = "{{#each o}}{{@index}}={{this}};{{/each}}"
        assert render_text(t, {"o": {"k": "v", "j": "w"}}) == "k=v;j=w;"

    def test_each_item_fields(self):
        t = "{{#each shots}}Shot {{this.id}}{{#if this.ctx}} (ctx){{/if}}\n{{/each}}"
        out = render_text(t, {"shots": [{"id": 1, "ctx": True}, {"id": 2}]})
        assert out == "Shot 1 (ctx)\nShot 2\n"

    def test_each_over_scalar_renders_nothing(self):
        assert render_text("[{{#each x}}y{{/each}}]", {"x": 3}) == "[]"

    def test_nested_each(self):
        t = "{{#each a}}{{#each this.b}}{{this}}{{/each}}|{{/each}}"
        assert render_text(t, {"a": [{"b": [1, 2]}, {"b": [3]}]}) == "12|3|"


class TestConstructs:
    def test_role_splits_messages(self):
        pieces = render_body('{{role "system"}}S{{role "user"}}U', {})
        assert kinds(pieces) == ["role", "text", "role", "text"]
        assert pieces[0].value == "system"

    @pytest.mark.parametrize("arg", ['"system"', "'user'", "assistant"])
    def test_role_accepts_quoted_and_bare(self, arg):
        assert render_body(f"{{{{role {arg}}}}}", {})[0].kind == "role"

    def test_role_rejects_unknown(self):
        with pytest.raises(TemplateSyntaxError, match="role"):
            render_body('{{role "tool"}}', {})

    def test_media_piece_carries_value_and_root(self):
        pieces = render_body("Look: {{media photo}}", {"photo": {"assetId": "a"}})
        media = pieces[-1]
        assert media.kind == "media"
        assert media.name == "photo" and media.root == "photo"
        assert media.value == {"assetId": "a"}

    def test_media_this_inside_each_uses_declared_path(self):
        pieces = render_body(
            "{{#each shots}}{{#each this.frames}}{{media this}}{{/each}}{{/each}}",
            {"shots": [{"frames": [{"assetId": "f1"}]}]},
        )
        media = [p for p in pieces if p.kind == "media"][0]
        assert media.name == "shots.frames" and media.root == "shots"

    def test_voice_piece(self):
        assert render_body("{{voice narrator}}", {"narrator": "v1"})[-1].kind == "voice"

    def test_output_schema_and_cache_pieces(self):
        assert kinds(render_body("{{outputSchema}}{{cache}}", {})) == ["output_schema", "cache"]

    def test_messages_variable_becomes_a_splice(self):
        pieces = render_body(
            "{{history}}",
            {"history": [{"role": "user", "content": "hi"}]},
            messages_names={"history"},
        )
        assert kinds(pieces) == ["first_variable", "messages"]

    def test_first_variable_marks_end_of_fixed_prefix(self):
        pieces = render_body("Fixed {{outputSchema}} {{x}} tail", {"x": "v"})
        assert kinds(pieces) == ["text", "output_schema", "text", "first_variable", "text"]
        assert pieces[0].value == "Fixed "

    def test_partial_is_reserved(self):
        with pytest.raises(PartialNotAvailableError, match="not available yet"):
            render_body("{{> other}}", {})

    def test_variants_grammar_has_no_partial_shorthand(self):
        with pytest.raises(TemplateSyntaxError):
            render_body("{{#unless x}}y{{/unless}}", {})


class TestSafety:
    def test_substituted_values_are_never_reparsed(self):
        assert render_text("{{x}}", {"x": "{{y}}", "y": "INJECTED"}) == "{{y}}"

    def test_media_values_are_never_reparsed(self):
        pieces = render_body("{{media m}}", {"m": "{{y}}", "y": "no"})
        assert pieces[-1].value == "{{y}}"

    @given(st.text(min_size=0, max_size=200))
    def test_any_text_value_round_trips_verbatim(self, value):
        assert render_text("[{{x}}]", {"x": value}) == f"[{value}]"

    @given(st.lists(st.text(max_size=20), max_size=20))
    def test_each_emits_every_item_verbatim(self, items):
        assert render_text("{{#each xs}}{{this}}|{{/each}}", {"xs": items}) == "".join(
            f"{i}|" for i in items
        )


class TestErrors:
    @pytest.mark.parametrize(
        ("template", "match"),
        [
            ("{{#if x}}", "Unclosed '#if'"),
            ("{{#each x}}", "Unclosed '#each'"),
            ("{{/if}}", "Unexpected"),
            ("{{}}", "Empty tag"),
            ("{{#if}}", "requires a variable"),
            ("{{#bogus x}}{{/bogus}}", "Unknown block tag"),
            ("{{media}}", "requires a variable"),
            ("{{x y}}", "Invalid expression"),
        ],
    )
    def test_syntax_errors_name_the_problem(self, template, match):
        with pytest.raises(TemplateSyntaxError, match=match):
            render_body(template, {})

    def test_line_and_column_are_reported(self):
        with pytest.raises(TemplateSyntaxError, match="line 2, column 3"):
            render_body("ok\n  {{#if x}}", {})

    def test_nesting_depth_bound(self):
        t = "{{#if a}}" * (MAX_NESTING_DEPTH + 1) + "x" + "{{/if}}" * (MAX_NESTING_DEPTH + 1)
        with pytest.raises(TemplateSyntaxError, match="nesting"):
            render_body(t, {"a": True})


class TestBudget:
    def test_output_bytes_bound(self):
        budget = RenderBudget(max_output_bytes=10)
        with pytest.raises(RenderedOutputTooLargeError):
            render_body("{{x}}", {"x": "a" * 11}, budget=budget)

    def test_iteration_bound_is_shared_across_loops(self):
        budget = RenderBudget(max_iterations=5)
        render_body("{{#each a}}{{/each}}", {"a": [0] * 3}, budget=budget)
        with pytest.raises(RenderedOutputTooLargeError, match="iterations"):
            render_body("{{#each a}}{{/each}}", {"a": [0] * 3}, budget=budget)

    def test_defaults_are_the_documented_constants(self):
        b = RenderBudget()
        assert (b.max_output_bytes, b.max_iterations) == (MAX_OUTPUT_BYTES, MAX_RENDER_ITERATIONS)

    def test_estimate_tokens(self):
        assert estimate_tokens("abcd" * 3) == 3
        assert estimate_tokens("") == 0


class TestDetection:
    def test_collects_roots_with_usage(self):
        found = detect_variables(
            "{{a}}{{#if b}}{{media c}}{{/if}}{{#each d}}{{this.e}}{{/each}}{{voice f}}"
        )
        assert found["a"].usages == {"text"}
        assert found["b"].usages == {"condition"}
        assert found["c"].usages == {"media"}
        assert found["d"].usages == {"list"} and found["d"].nested == {"e": {"text"}}
        assert found["f"].usages == {"voice"}

    def test_nested_media_under_each(self):
        found = detect_variables("{{#each s}}{{#each this.frames}}{{media this}}{{/each}}{{/each}}")
        assert found["s"].nested["frames"] == {"list", "media"}

    def test_count_constructs(self):
        assert count_constructs('{{role "user"}}{{cache}}{{cache}}{{outputSchema}}') == {
            "role": 1,
            "cache": 2,
            "output_schema": 1,
        }


class TestValidateBody:
    def test_undeclared_is_an_error_with_position(self):
        result = validate_body("x\n{{nope}}", {})
        assert not result.valid
        assert result.errors[0].line == 2 and "not declared" in result.errors[0].message

    def test_unused_text_variable_is_a_warning(self):
        result = validate_body("x", {"y": "text"})
        assert result.valid and "never referenced" in result.warnings[0].message

    def test_unused_media_variable_is_not_a_warning(self):
        assert validate_body("x", {"img": "image"}).warnings == []

    @pytest.mark.parametrize(
        ("template", "declared", "match"),
        [
            ("{{media x}}", {"x": "text"}, "needs a media variable"),
            ("{{voice x}}", {"x": "text"}, "needs a voice variable"),
            ("{{#each x}}{{/each}}", {"x": "number"}, "iterated"),
            ("{{x}}", {"x": "image"}, "place it with"),
            ("{{x.y}}", {"x": "text"}, "list or object"),
        ],
    )
    def test_usage_contradicting_declared_type(self, template, declared, match):
        result = validate_body(template, declared)
        assert not result.valid and match in result.errors[0].message

    def test_each_over_a_media_list_is_allowed(self):
        assert validate_body("{{#each frames}}{{media this}}{{/each}}", {"frames": "image"}).valid

    def test_syntax_error_is_reported_not_raised(self):
        result = validate_body("{{#if x}}", {"x": "text"})
        assert not result.valid and result.errors[0].field == "body"

    def test_field_name_is_carried(self):
        assert (
            validate_body("{{nope}}", {}, field_name="instructions").errors[0].field
            == "instructions"
        )
