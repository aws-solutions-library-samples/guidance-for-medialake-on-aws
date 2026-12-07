"""domain.trigger_form — declaration and value validation, defaults."""

from __future__ import annotations

import pytest
from domain.trigger_form import (
    FIELD_TYPES,
    apply_trigger_form_defaults,
    declared_fields,
    validate_trigger_form_declaration,
    validate_trigger_form_values,
)

RATIOS = {
    "name": "aspect_ratios",
    "type": "multiselect",
    "label": "Aspect ratios",
    "required": True,
    "default": ["9x16"],
    "options": [{"value": "9x16", "label": "9:16"}, {"value": "1x1", "label": "1:1"}],
}
FRAMING = {
    "name": "framing",
    "type": "select",
    "label": "Framing",
    "default": "center_crop",
    "options": [{"value": "center_crop", "label": "Crop"}, {"value": "letterbox", "label": "Box"}],
}
NOTE = {"name": "note", "type": "text", "label": "Note"}
LIMIT = {"name": "limit", "type": "number", "label": "Limit"}
FLAG = {"name": "flag", "type": "boolean", "label": "Flag", "default": False}
DECL = [RATIOS, FRAMING, NOTE, LIMIT, FLAG]


class TestDeclaration:
    def test_well_formed_declaration_has_no_errors(self):
        assert validate_trigger_form_declaration(DECL) == []
        assert validate_trigger_form_declaration([]) == []
        assert validate_trigger_form_declaration(None) == []

    def test_every_rendered_type_is_known(self):
        assert {
            "text",
            "textarea",
            "json",
            "number",
            "boolean",
            "select",
            "multiselect",
        } == FIELD_TYPES

    @pytest.mark.parametrize(
        ("field", "fragment"),
        [
            ({"type": "text", "label": "x"}, "non-empty 'name'"),
            ({"name": "a", "type": "colour", "label": "x"}, "unknown type"),
            ({"name": "a", "type": "text"}, "needs a 'label'"),
            ({"name": "a", "type": "select", "label": "x"}, "needs options[]"),
            (
                {
                    "name": "a",
                    "type": "select",
                    "label": "x",
                    "options": [{"value": "p"}],
                    "default": "q",
                },
                "default must be one of",
            ),
            (
                {"name": "a", "type": "number", "label": "x", "default": "ten"},
                "default must be a number",
            ),
            ("not-a-field", "must be an object"),
        ],
    )
    def test_malformed_fields_are_named(self, field, fragment):
        errors = validate_trigger_form_declaration([field])
        assert errors and fragment in errors[0], errors

    def test_duplicate_names_are_refused(self):
        errors = validate_trigger_form_declaration([NOTE, NOTE])
        assert any("repeats" in e for e in errors)

    def test_not_a_list(self):
        assert validate_trigger_form_declaration({"name": "a"}) == [
            "trigger_form must be a list of fields"
        ]

    def test_declared_fields_skips_junk(self):
        assert declared_fields([NOTE, "x", {"type": "text"}, None]) == [NOTE]
        assert declared_fields("nope") == []


class TestValues:
    def test_valid_values_pass(self):
        assert (
            validate_trigger_form_values(
                DECL,
                {
                    "aspect_ratios": ["9x16", "1x1"],
                    "framing": "letterbox",
                    "limit": 3,
                    "flag": True,
                },
            )
            == []
        )

    def test_required_missing(self):
        errors = validate_trigger_form_values(DECL, {})
        assert errors == ["Missing required trigger-form field 'aspect_ratios'"]
        assert validate_trigger_form_values(DECL, {"aspect_ratios": []}) == errors

    def test_unknown_key(self):
        errors = validate_trigger_form_values(DECL, {"aspect_ratios": ["9x16"], "nope": 1})
        assert errors == ["Unknown trigger-form field 'nope'"]

    def test_select_must_be_an_option(self):
        errors = validate_trigger_form_values(DECL, {"aspect_ratios": ["9x16"], "framing": "smart"})
        assert len(errors) == 1 and "framing" in errors[0] and "center_crop" in errors[0]

    def test_multiselect_must_be_options(self):
        errors = validate_trigger_form_values(DECL, {"aspect_ratios": ["9x16", "4x3"]})
        assert len(errors) == 1 and "4x3" in errors[0]
        errors = validate_trigger_form_values(DECL, {"aspect_ratios": [1]})
        assert len(errors) == 1 and "list of options" in errors[0]
        errors = validate_trigger_form_values(DECL, {"aspect_ratios": ["9x16", "9x16"]})
        assert len(errors) == 1 and "repeats" in errors[0]

    def test_multiselect_accepts_a_lone_option_string(self):
        """A plain select control may post one string; it is one selection."""
        assert validate_trigger_form_values(DECL, {"aspect_ratios": "9x16"}) == []

    def test_number_and_boolean_types(self):
        assert validate_trigger_form_values(DECL, {"aspect_ratios": ["9x16"], "limit": "3"})[
            0
        ].startswith("Trigger-form field 'limit' must be a number")
        assert validate_trigger_form_values(DECL, {"aspect_ratios": ["9x16"], "limit": True})
        assert validate_trigger_form_values(DECL, {"aspect_ratios": ["9x16"], "flag": "yes"})[
            0
        ].startswith("Trigger-form field 'flag' must be true or false")
        assert (
            validate_trigger_form_values(
                DECL, {"aspect_ratios": ["9x16"], "limit": 2.5, "flag": False}
            )
            == []
        )

    def test_text_accepts_any_json_value(self):
        """Historical behaviour: a dict in a text field is masked, not refused."""
        assert (
            validate_trigger_form_values(
                DECL, {"aspect_ratios": ["9x16"], "note": {"api_key": "x"}}
            )
            == []
        )

    def test_no_declaration_accepts_anything(self):
        assert validate_trigger_form_values([], {"whatever": 1}) == []


class TestDefaults:
    def test_omitted_fields_take_declared_defaults(self):
        out = apply_trigger_form_defaults(DECL, {"note": "hi"})
        assert out == {
            "note": "hi",
            "aspect_ratios": ["9x16"],
            "framing": "center_crop",
            "flag": False,
        }

    def test_submitted_values_win(self):
        out = apply_trigger_form_defaults(
            DECL, {"aspect_ratios": ["1x1"], "framing": "letterbox", "flag": True}
        )
        assert (
            out["aspect_ratios"] == ["1x1"]
            and out["framing"] == "letterbox"
            and out["flag"] is True
        )

    def test_lone_multiselect_string_becomes_a_list(self):
        assert apply_trigger_form_defaults(DECL, {"aspect_ratios": "1x1"})["aspect_ratios"] == [
            "1x1"
        ]

    def test_fields_without_a_default_are_dropped_when_empty(self):
        out = apply_trigger_form_defaults(
            DECL, {"aspect_ratios": ["9x16"], "note": "", "limit": None}
        )
        assert "note" not in out and "limit" not in out

    def test_undeclared_keys_pass_through(self):
        assert apply_trigger_form_defaults([], {"x": 1}) == {"x": 1}

    def test_default_value_spelling_is_accepted(self):
        field = {
            "name": "q",
            "type": "select",
            "label": "Q",
            "defaultValue": "a",
            "options": [{"value": "a"}],
        }
        assert apply_trigger_form_defaults([field], {}) == {"q": "a"}
