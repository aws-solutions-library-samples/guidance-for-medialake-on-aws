"""Tests for the domain-agnostic modify-and-replay override mechanism.

The properties that matter are the safety ones. Modify-and-replay is the most
dangerous action in the failed-message inbox: it writes operator-authored data back
into a live processing path. So the mechanism must bound what can be set, must never
mutate the audit record, and must refuse a no-op dressed up as an action.

The domain vocabularies (media types, dedup strategies) are deliberately tested in
their owning domain, not here.
"""

from __future__ import annotations

from typing import ClassVar

import pytest
from shared_utilities.replay_override import (
    OVERRIDES_KEY,
    FieldSpec,
    OverrideError,
    OverrideSpec,
    apply_overrides_to_event,
    merge_fields,
    validate_overrides,
)

COLOURS = frozenset({"red", "green", "blue"})

CLOSED_SPEC = OverrideSpec(
    name="paint",
    fields=(
        FieldSpec("colour", allowed=COLOURS),
        FieldSpec("finish"),  # open string
    ),
)

REQUIRED_SPEC = OverrideSpec(
    name="routing",
    fields=(FieldSpec("strategy", allowed=frozenset({"direct", "queued"}), required=True),),
)

SPECS = (CLOSED_SPEC, REQUIRED_SPEC)


class TestValidateOverrides:
    def test_accepts_a_value_from_the_closed_vocabulary(self):
        assert validate_overrides(SPECS, {"paint": {"colour": "red"}}) == {
            "paint": {"colour": "red"}
        }

    def test_rejects_a_value_outside_the_closed_vocabulary(self):
        with pytest.raises(OverrideError, match=r"paint\.colour"):
            validate_overrides(SPECS, {"paint": {"colour": "octarine"}})

    def test_open_field_accepts_any_string(self):
        """An unseen-but-legitimate value must not be blocked by a stale allowlist."""
        result = validate_overrides(SPECS, {"paint": {"finish": "iridescent-2027"}})
        assert result == {"paint": {"finish": "iridescent-2027"}}

    def test_error_names_both_group_and_field(self):
        """'invalid strategy override' alone forces the reader to guess the group."""
        with pytest.raises(OverrideError, match=r"routing\.strategy"):
            validate_overrides(SPECS, {"routing": {"strategy": "telepathy"}})

    def test_required_field_missing_raises(self):
        with pytest.raises(OverrideError, match=r"routing\.strategy override: required"):
            validate_overrides(SPECS, {"routing": {"note": "no strategy here"}})

    def test_unknown_fields_are_dropped_not_rejected(self):
        """An older service must apply what it understands, not strand the message."""
        result = validate_overrides(SPECS, {"paint": {"colour": "blue", "sparkle": True}})
        assert result == {"paint": {"colour": "blue"}}

    def test_unknown_group_is_rejected(self):
        """A group nobody declared is a caller bug, not forward compatibility."""
        with pytest.raises(OverrideError, match="unknown override group: varnish"):
            validate_overrides(SPECS, {"varnish": {"colour": "red"}})

    def test_multiple_groups_combine(self):
        result = validate_overrides(
            SPECS, {"paint": {"colour": "green"}, "routing": {"strategy": "direct"}}
        )
        assert result == {"paint": {"colour": "green"}, "routing": {"strategy": "direct"}}

    @pytest.mark.parametrize("payloads", [{}, {"paint": None}, {"paint": {}}])
    def test_empty_override_is_rejected(self, payloads):
        """A replay with no override is a plain replay; pretending otherwise misleads."""
        with pytest.raises(OverrideError, match="at least one override is required"):
            validate_overrides(SPECS, payloads)

    def test_empty_override_error_lists_supported_groups(self):
        with pytest.raises(OverrideError, match="paint, routing"):
            validate_overrides(SPECS, {})

    def test_none_valued_fields_are_skipped(self):
        result = validate_overrides(SPECS, {"paint": {"colour": "red", "finish": None}})
        assert result == {"paint": {"colour": "red"}}


class TestApplyOverridesToEvent:
    OVERRIDE: ClassVar[dict[str, dict[str, str]]] = {"paint": {"colour": "red"}}

    def test_embeds_under_the_single_envelope_key(self):
        modified = apply_overrides_to_event({"detail": {}}, self.OVERRIDE)
        assert modified[OVERRIDES_KEY] == self.OVERRIDE

    def test_does_not_mutate_the_original(self):
        """The original is the audit record of what failed — it must survive a replay."""
        original = {"detail": {"bucket": {"name": "b"}}}
        apply_overrides_to_event(original, self.OVERRIDE)
        assert OVERRIDES_KEY not in original

    def test_preserves_the_original_payload(self):
        original = {"detail": {"bucket": {"name": "b"}}, "source": "x"}
        modified = apply_overrides_to_event(original, self.OVERRIDE)
        assert modified["detail"] == original["detail"]
        assert modified["source"] == "x"

    def test_accepts_a_json_string(self):
        """The store keeps raw message bodies as text."""
        modified = apply_overrides_to_event('{"detail": {}}', self.OVERRIDE)
        assert modified[OVERRIDES_KEY] == self.OVERRIDE

    def test_rejects_invalid_json(self):
        with pytest.raises(OverrideError, match="not valid JSON"):
            apply_overrides_to_event("{not json", self.OVERRIDE)

    @pytest.mark.parametrize("body", ["[1,2,3]", '"a string"', "42"])
    def test_rejects_json_that_is_not_an_object(self, body):
        """A JSON array would silently accept an override key it cannot carry."""
        with pytest.raises(OverrideError, match="must decode to an object"):
            apply_overrides_to_event(body, self.OVERRIDE)

    @pytest.mark.parametrize("body", [None, 42, [1, 2]])
    def test_rejects_unreplayable_originals(self, body):
        with pytest.raises(OverrideError, match="missing or not replayable"):
            apply_overrides_to_event(body, self.OVERRIDE)


class TestMergeFields:
    FIELDS = ("colour", "finish")

    def test_override_wins_for_named_fields(self):
        base = {"colour": "blue", "finish": "matte"}
        assert merge_fields(base, {"colour": "red"}, self.FIELDS) == {
            "colour": "red",
            "finish": "matte",
        }

    def test_no_override_returns_the_base(self):
        base = {"colour": "blue"}
        assert merge_fields(base, None, self.FIELDS) == base

    def test_does_not_mutate_the_base(self):
        base = {"colour": "blue"}
        merge_fields(base, {"colour": "red"}, self.FIELDS)
        assert base == {"colour": "blue"}

    def test_fields_outside_the_allowlist_are_ignored(self):
        """An override must not be able to introduce keys the base never had."""
        merged = merge_fields({"colour": "blue"}, {"owner": "attacker"}, self.FIELDS)
        assert merged == {"colour": "blue"}

    def test_none_valued_override_does_not_clear_the_base(self):
        merged = merge_fields({"colour": "blue"}, {"colour": None}, self.FIELDS)
        assert merged["colour"] == "blue"


class TestSpecHelpers:
    def test_field_names(self):
        assert CLOSED_SPEC.field_names() == ("colour", "finish")

    def test_specs_are_immutable(self):
        with pytest.raises(AttributeError):
            CLOSED_SPEC.name = "other"  # type: ignore[misc]
