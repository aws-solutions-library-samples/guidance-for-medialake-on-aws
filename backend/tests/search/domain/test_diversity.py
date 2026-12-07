"""The per-asset row cap.

The property that matters most is the one about PAGES, and it is asserted here as an
ordering property rather than by driving pagination: the cap must be a function of the
whole ordered set, so that capping a prefix and capping the set agree on that prefix. A cap
applied per page satisfies neither, and its symptom is subtle — page 2 shows exactly the
rows page 1 suppressed, so the suppression reads as a deliberate reordering.

"""

from __future__ import annotations

import pytest
from domain.diversity import (
    DEFAULT_MAX_ROWS_PER_ASSET,
    apply_diversity_cap,
    asset_id_of_document,
    rows_per_asset,
)
from domain.profile import DEFAULT_MAX_ROWS_PER_ASSET as PROFILE_DEFAULT


def _segment(asset_id: str, segment_id: str) -> dict:
    return {
        "document_kind": "segment",
        "asset_id": asset_id,
        "segment_id": segment_id,
    }


def _asset(asset_id: str) -> dict:
    return {"document_kind": "asset", "asset_id": asset_id}


def _entity(entity_id: str) -> dict:
    return {"document_kind": "entity", "entity_id": entity_id}


class TestTheCap:
    def test_an_asset_never_exceeds_its_cap(self):
        rows = [_segment("a1", f"s{i}") for i in range(10)]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=3)
        assert len(outcome.rows) == 3
        assert outcome.rows_suppressed == 7

    def test_the_rows_kept_are_the_leading_ones(self):
        """Under a relevance sort the leading rows are the highest-scoring. Choosing "the
        best N" instead would need a second comparison and would let the cap reorder rows
        relative to each other; keeping a prefix cannot."""
        rows = [_segment("a1", "s0"), _segment("a1", "s1"), _segment("a1", "s2")]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=2)
        assert [r["segment_id"] for r in outcome.rows] == ["s0", "s1"]

    def test_relative_order_is_preserved(self):
        rows = [
            _segment("a1", "s0"),
            _segment("a2", "s1"),
            _segment("a1", "s2"),
            _segment("a2", "s3"),
        ]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=1)
        assert [r["segment_id"] for r in outcome.rows] == ["s0", "s1"]

    def test_other_assets_are_untouched(self):
        rows = [_segment("a1", f"s{i}") for i in range(5)] + [_segment("a2", "t0")]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=2)
        assert rows_per_asset(outcome.rows) == {"a1": 2, "a2": 1}

    def test_a_set_already_under_the_cap_is_returned_unchanged(self):
        rows = [_segment("a1", "s0"), _segment("a2", "s1")]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=3)
        assert outcome.rows == rows
        assert outcome.rows_suppressed == 0
        assert outcome.assets_capped == ()

    def test_an_empty_set_is_not_an_error(self):
        outcome = apply_diversity_cap([], max_rows_per_asset=3)
        assert outcome.rows == []
        assert outcome.rows_suppressed == 0


class TestRowsWithoutAnAsset:
    def test_an_entity_row_is_never_suppressed(self):
        """Entities have no asset to be diverse across, and bucketing them under a missing
        key would let one unrelated row suppress another."""
        rows = [_entity(f"e{i}") for i in range(10)]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=1)
        assert len(outcome.rows) == 10
        assert outcome.rows_suppressed == 0

    def test_entities_do_not_consume_an_assets_budget(self):
        rows = [_entity("e0"), _segment("a1", "s0"), _entity("e1"), _segment("a1", "s1")]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=2)
        assert len(outcome.rows) == 4

    def test_an_empty_asset_id_counts_as_absent(self):
        """``""`` is not an asset. Treating it as one would make every id-less row share a
        single bucket."""
        rows = [{"document_kind": "segment", "asset_id": ""} for _ in range(5)]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=1)
        assert len(outcome.rows) == 5


class TestTheAssetsOwnRowCountsTowardTheCap:
    def test_an_asset_row_consumes_budget(self):
        """ "At most three rows about this asset" is the sentence the setting makes.
        Excluding the asset row would make the real ceiling N+1 and quietly differ from
        what the operator set."""
        rows = [_asset("a1"), _segment("a1", "s0"), _segment("a1", "s1"), _segment("a1", "s2")]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=3)
        assert len(outcome.rows) == 3
        assert outcome.rows[0]["document_kind"] == "asset"

    def test_at_a_cap_of_one_the_leading_row_wins(self):
        rows = [_asset("a1"), _segment("a1", "s0")]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=1)
        assert [r["document_kind"] for r in outcome.rows] == ["asset"]


class TestItIsAFunctionOfTheWholeSetNotAPage:
    """The property that makes per-page application detectably wrong."""

    def test_capping_a_prefix_agrees_with_capping_the_set(self):
        """Capping the whole set and then taking the first k rows must equal capping the
        first k' rows that produced them. Per-page capping breaks this: the counter resets,
        so a later page re-admits what an earlier one suppressed."""
        rows = [_segment("a1", f"s{i}") for i in range(6)] + [
            _segment("a2", f"t{i}") for i in range(6)
        ]
        whole = apply_diversity_cap(rows, max_rows_per_asset=2).rows
        prefix = apply_diversity_cap(rows[:6], max_rows_per_asset=2).rows
        assert [r["segment_id"] for r in prefix] == [
            r["segment_id"] for r in whole if r["segment_id"].startswith("s")
        ]

    def test_a_suppressed_row_never_reappears_later_in_the_output(self):
        rows = [_segment("a1", f"s{i}") for i in range(10)]
        kept = {r["segment_id"] for r in apply_diversity_cap(rows, max_rows_per_asset=3).rows}
        assert kept == {"s0", "s1", "s2"}

    def test_the_cap_is_idempotent(self):
        """Applying it twice must change nothing. If it did, running it once at
        materialization and again anywhere downstream would silently shrink the set."""
        rows = [_segment("a1", f"s{i}") for i in range(8)]
        once = apply_diversity_cap(rows, max_rows_per_asset=3)
        twice = apply_diversity_cap(once.rows, max_rows_per_asset=3)
        assert twice.rows == once.rows
        assert twice.rows_suppressed == 0


class TestReporting:
    def test_it_names_the_assets_that_hit_the_cap(self):
        """A cap that reports nothing is indistinguishable from a corpus that happened to
        be diverse, and the difference decides whether an operator raises the cap or goes
        looking at their ingest."""
        rows = [_segment("a1", f"s{i}") for i in range(5)] + [_segment("a2", "t0")]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=2)
        assert outcome.assets_capped == ("a1",)

    def test_capped_assets_are_reported_once_each_in_first_seen_order(self):
        rows = [
            _segment("a2", "t0"),
            _segment("a2", "t1"),
            _segment("a1", "s0"),
            _segment("a1", "s1"),
            _segment("a2", "t2"),
            _segment("a1", "s2"),
        ]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=1)
        assert outcome.assets_capped == ("a2", "a1")

    def test_the_plan_entry_carries_the_cap_and_its_effect(self):
        rows = [_segment("a1", f"s{i}") for i in range(5)]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=2)
        assert outcome.as_plan_entry(max_rows_per_asset=2) == {
            "maxRowsPerAsset": 2,
            "rowsSuppressed": 3,
            "assetsCapped": ["a1"],
        }


class TestARefusedCap:
    @pytest.mark.parametrize("cap", [0, -1])
    def test_a_cap_below_one_raises(self, cap):
        """The publish gate refuses it, so reaching here means it came from somewhere the
        gate does not cover — and silently suppressing every row would return an empty set
        while reporting a policy that appeared to work."""
        with pytest.raises(ValueError, match="at least 1"):
            apply_diversity_cap([_segment("a1", "s0")], max_rows_per_asset=cap)


class TestFusedRowsAreSupported:
    def test_the_asset_id_is_read_through_a_fused_rows_document(self):
        """The cap runs AFTER fusion, where a row may still be a `FusedRow` wrapping its
        document rather than the document itself."""
        from domain.fusion import FusedRow

        row = FusedRow(
            key=("segment", "a1", 0, 1),
            score=0.5,
            matched_by=("assets",),
            document=_segment("a1", "s0"),
        )
        assert asset_id_of_document(row) == "a1"

    def test_fused_rows_are_capped_like_documents(self):
        from domain.fusion import FusedRow

        rows = [
            FusedRow(
                key=i, score=1.0 / (i + 1), matched_by=("c",), document=_segment("a1", f"s{i}")
            )
            for i in range(5)
        ]
        outcome = apply_diversity_cap(rows, max_rows_per_asset=2)
        assert len(outcome.rows) == 2

    def test_a_fused_row_with_no_document_is_never_suppressed(self):
        from domain.fusion import FusedRow

        rows = [FusedRow(key=i, score=1.0, matched_by=("c",)) for i in range(4)]
        assert len(apply_diversity_cap(rows, max_rows_per_asset=1).rows) == 4


class TestTheDefaultMatchesTheProfile:
    def test_the_restated_default_agrees_with_the_profile_model(self):
        """This module deliberately has no import back into the profile, so the constant is
        restated — and a restated constant drifts. A cap of 3 here and 5 there would make
        the applied policy differ from the published one."""
        assert DEFAULT_MAX_ROWS_PER_ASSET == PROFILE_DEFAULT
