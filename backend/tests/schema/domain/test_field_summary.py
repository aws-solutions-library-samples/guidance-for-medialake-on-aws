"""The field summary a type's publish event carries."""

from __future__ import annotations

from types import SimpleNamespace

from domain.field_summary import (
    MAX_SUMMARY_BYTES,
    allowed_values,
    summarise_resolved,
    summary_of_resolved,
    within_budget,
)


def _resolved(**overrides) -> SimpleNamespace:
    values = {
        "name": "setup",
        "display_name": "Setup",
        "field_type": "string",
        "constraints": {},
        "required": False,
        "capability": SimpleNamespace(editable=True),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class TestVocabulary:
    def test_reads_both_spellings_in_declared_order(self):
        assert allowed_values({"allowedValues": ["b", "a"]}) == ["b", "a"]
        assert allowed_values({"enum": ["y", "x"]}) == ["y", "x"]

    def test_no_vocabulary_is_none_not_empty(self):
        assert allowed_values(None) is None
        assert allowed_values({}) is None
        assert allowed_values({"enum": []}) is None


class TestResolvedFields:
    def test_a_tightened_vocabulary_is_the_one_summarised(self):
        summary = summary_of_resolved(
            _resolved(field_type="enum", constraints={"enum": ["INT", "EXT"]}, required=True)
        )
        assert summary["allowed_values"] == ["INT", "EXT"]
        assert summary["required"] is True
        assert summary["system_defined"] is False

    def test_a_field_nobody_may_edit_says_so_through_its_capability(self):
        summary = summary_of_resolved(_resolved(capability=SimpleNamespace(editable=False)))
        assert summary["editable"] is False

    def test_a_display_name_falls_back_to_the_name(self):
        assert summary_of_resolved(_resolved(display_name=""))["display_name"] == "setup"

    def test_only_type_catalog_scopes_are_summarised(self):
        assert summarise_resolved("relationship", [_resolved()])
        assert summarise_resolved("asset", [_resolved()]) is None


class TestTheByteBudget:
    """EventBridge caps a detail at 256KB and emission failures are swallowed, so an
    oversized summary would silently stop the type catalog refreshing. Past its budget the
    summary is dropped — read by every consumer as UNKNOWN, never as "no fields"."""

    def test_a_summary_within_budget_is_kept(self):
        summary = [{"name": "a", "type": "string"}]
        assert within_budget(summary) == summary

    def test_a_summary_past_budget_is_dropped_not_truncated(self):
        """Truncating would present a partial field set as the whole one — the very claim
        that fails every binding the missing fields would have satisfied."""
        summary = [
            {"name": f"field{i}", "type": "enum", "allowed_values": ["v" * 200] * 40}
            for i in range(20)
        ]
        assert within_budget(summary) is None

    def test_the_budget_leaves_room_for_the_rest_of_the_event(self):
        assert MAX_SUMMARY_BYTES <= 64 * 1024
