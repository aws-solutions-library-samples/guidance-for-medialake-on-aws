"""The field summary a type's publish event carries."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from domain.errors import ZeroResolvedFieldsError
from domain.field_summary import (
    MAX_SUMMARY_BYTES,
    allowed_values,
    summarise_major,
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


class TestAMajorIsSummarisedOneWay:
    """``summarise_major`` is what both producers of ``BlockVersionPublished`` call."""

    def _block(self, scope: str) -> SimpleNamespace:
        return SimpleNamespace(scope=scope, block_id="blk-1")

    def test_a_scope_no_type_catalog_projects_is_not_resolved(self):
        with patch("domain.field_summary.resolve_block_major") as resolve:
            assert summarise_major(self._block("asset"), SimpleNamespace(major=1)) is None
        resolve.assert_not_called()

    def test_an_entity_major_is_summarised_in_the_resolved_order(self):
        fields = [_resolved(name="b"), _resolved(name="a")]
        with patch("domain.field_summary.resolve_block_major", return_value=fields):
            summary = summarise_major(self._block("entity"), SimpleNamespace(major=1))
        assert [f["name"] for f in summary] == ["b", "a"]

    def test_a_major_past_its_budget_is_unknown(self):
        fields = [
            _resolved(name=f"f{i}", field_type="enum", constraints={"enum": ["v" * 200] * 40})
            for i in range(20)
        ]
        with patch("domain.field_summary.resolve_block_major", return_value=fields):
            assert summarise_major(self._block("relationship"), SimpleNamespace(major=1)) is None

    def test_a_major_that_resolves_to_nothing_is_unknown_not_an_error(self):
        with patch(
            "domain.field_summary.resolve_block_major",
            side_effect=ZeroResolvedFieldsError("empty"),
        ):
            assert summarise_major(self._block("entity"), SimpleNamespace(major=1)) is None
