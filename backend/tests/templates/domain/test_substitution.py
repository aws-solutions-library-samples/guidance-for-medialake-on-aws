"""Tests for variable substitution."""

from __future__ import annotations

import pytest

from templates.domain.errors import UnresolvedVariableError
from templates.domain.substitution import find_placeholders, substitute


class TestFindPlaceholders:
    def test_it_finds_references_in_strings(self):
        assert find_placeholders("hello ${name}") == {"name"}

    def test_it_walks_nested_structures(self):
        body = {"a": [{"b": "${one}"}], "c": {"d": "${two}"}}
        assert find_placeholders(body) == {"one", "two"}

    def test_it_finds_references_in_keys(self):
        # A manifest may key a map by a variable, and a key left unsubstituted is a
        # body the destination reads under the wrong name.
        assert find_placeholders({"${key_var}": 1}) == {"key_var"}

    def test_it_ignores_shapes_that_are_not_media_lake_variables(self):
        # A loose pattern would mangle another template engine's syntax that happens
        # to live inside a resource body.
        assert find_placeholders("$notavar {plain} ${{nested}} ${1bad} ${a-b}") == set()

    def test_there_is_no_escape_syntax_and_that_is_deliberate(self):
        # `$${name}` does NOT escape — the inner `${name}` still matches. No escape
        # was specified, and inventing one here would mean a body written against it
        # behaves differently from a body written against publish-time lint. A body
        # that needs a literal `${...}` is currently unrepresentable; that is a real
        # limitation and belongs in the manifest schema, not in a regex.
        assert find_placeholders("$${name}") == {"name"}

    def test_it_returns_nothing_for_a_body_with_no_references(self):
        assert find_placeholders({"a": 1, "b": [True, None]}) == set()


class TestTotality:
    def test_an_unresolved_reference_raises_rather_than_substituting_blank(self):
        # An unresolved ${...} must never reach a destination. Three compliant
        # implementations (empty string, omit the key, leave the token) would produce
        # three different runtime outcomes past the boundary.
        with pytest.raises(UnresolvedVariableError) as exc:
            substitute({"name": "${missing}"}, {})
        assert exc.value.error_code == "TEMPLATE-013"

    def test_every_missing_reference_is_named_at_once(self):
        # Fixing them one round trip at a time is the difference between one
        # correction and five.
        with pytest.raises(UnresolvedVariableError) as exc:
            substitute({"a": "${one}", "b": "${two}", "c": "${three}"}, {})
        message = str(exc.value)
        assert "${one}" in message and "${two}" in message and "${three}" in message

    def test_a_partially_supplied_set_still_raises(self):
        with pytest.raises(UnresolvedVariableError):
            substitute({"a": "${one}", "b": "${two}"}, {"one": 1})

    def test_a_supplied_none_value_counts_as_resolved(self):
        # Explicitly supplying null is a decision; it is not the same as omitting.
        assert substitute({"a": "${one}"}, {"one": None}) == {"a": None}


class TestTypePreservation:
    def test_a_whole_value_reference_preserves_the_variables_type(self):
        # {"retries": "${n}"} with n=3 must be the integer 3, or the destination's
        # own schema validation rejects a body that was substituted correctly.
        assert substitute({"retries": "${n}"}, {"n": 3}) == {"retries": 3}

    def test_a_whole_value_boolean_stays_a_boolean(self):
        assert substitute({"on": "${flag}"}, {"flag": True}) == {"on": True}

    def test_a_whole_value_structure_is_inserted_as_a_structure(self):
        assert substitute({"cfg": "${c}"}, {"c": {"k": 1}}) == {"cfg": {"k": 1}}

    def test_an_embedded_reference_interpolates_as_text(self):
        assert substitute({"n": "pre-${x}-post"}, {"x": 7}) == {"n": "pre-7-post"}

    def test_an_embedded_boolean_renders_json_shaped_not_python_shaped(self):
        # "True" in a JSON body is a string a destination will not recognise.
        assert substitute({"n": "v=${flag}"}, {"flag": True}) == {"n": "v=true"}

    def test_an_embedded_none_renders_empty(self):
        assert substitute({"n": "v=${x}"}, {"x": None}) == {"n": "v="}

    def test_an_embedded_structure_is_refused_rather_than_repr_ed(self):
        # Emitting a Python repr into a resource body is worse than failing.
        with pytest.raises(UnresolvedVariableError) as exc:
            substitute({"n": "v=${c}"}, {"c": {"k": 1}})
        assert "whole value" in str(exc.value)


class TestSubstitutionSurface:
    def test_it_substitutes_into_nested_lists_and_dicts(self):
        body = {"nodes": [{"id": "n1", "params": {"name": "${pipeline_name}"}}]}
        result = substitute(body, {"pipeline_name": "demo"})
        assert result["nodes"][0]["params"]["name"] == "demo"

    def test_it_substitutes_into_keys(self):
        assert substitute({"${k}": "v"}, {"k": "real_key"}) == {"real_key": "v"}

    def test_it_substitutes_a_bare_string_body(self):
        # Display names and target references are strings, not documents.
        assert substitute("${pipeline_name} proxy", {"pipeline_name": "Video"}) == "Video proxy"

    def test_the_same_reference_can_appear_many_times(self):
        assert substitute(["${x}", "${x}"], {"x": 1}) == [1, 1]

    def test_the_input_is_not_mutated(self):
        # The plan is re-read by every task and must not be consumed by substituting
        # into it.
        body = {"a": "${x}"}
        substitute(body, {"x": 1})
        assert body == {"a": "${x}"}

    def test_variable_names_are_matched_verbatim(self):
        # User-authored keys, never case-transformed.
        assert substitute({"a": "${slack_channel_id_2}"}, {"slack_channel_id_2": "C1"}) == {
            "a": "C1"
        }

    def test_a_name_differing_only_in_case_does_not_satisfy_a_reference(self):
        with pytest.raises(UnresolvedVariableError):
            substitute({"a": "${myVar}"}, {"myvar": 1})

    def test_non_string_scalars_pass_through_untouched(self):
        assert substitute({"a": 1, "b": None, "c": False}, {}) == {"a": 1, "b": None, "c": False}
