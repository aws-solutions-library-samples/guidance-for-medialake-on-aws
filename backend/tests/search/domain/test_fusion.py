"""Rank-space fusion across channels.

The claims worth pinning are the ones that make per-kind indexes viable at all:

1. **Fusion never reads a score's scale.** Multiplying one channel's scores by a
   thousand must not move a single row, because that is the incomparability the unified
   index existed to avoid and fusion is what replaces it.
2. **The ordering is TOTAL and reproducible.** A partial order would let two identical
   requests paginate differently — a correctness bug, not a quality one.
3. **Interval-bearing kinds join on the moment, not on an id.** Channels sit at
   different grains, so no per-channel id matches across them.
4. **Weights act in rank space**, which is what keeps them scale-free.
5. **`matched_by` is carried**, because a hybrid score is otherwise unfalsifiable.

"""

from __future__ import annotations

import pytest
from domain.fusion import (
    DEFAULT_RRF_K,
    ChannelHit,
    Combination,
    FusionStrategy,
    Normalization,
    convex_combination,
    hits_from_documents,
    join_key,
    normalize_scores,
    rrf,
)


def _hits(channel: str, keys, *, scores=None) -> list[ChannelHit]:
    return [
        ChannelHit(
            key=k,
            rank=i,
            score=(scores[i - 1] if scores else None),
            channel_id=channel,
        )
        for i, k in enumerate(keys, start=1)
    ]


class TestRrfIgnoresScale:
    def test_scaling_one_channels_scores_changes_nothing(self):
        """The property that makes per-kind indexes work.

        BM25's IDF and length normalization are per-collection, so a segment's 2.43 and
        an asset's 12.4 are not on one scale. RRF reads only rank, so the scale cannot
        reach the ordering.
        """
        small = [("assets", _hits("assets", "abc", scores=[0.01, 0.005, 0.001]))]
        large = [("assets", _hits("assets", "abc", scores=[9100.0, 4400.0, 12.0]))]
        assert [r.key for r in rrf(small)] == [r.key for r in rrf(large)]

    def test_a_channel_with_no_scores_at_all_still_fuses(self):
        """A vector channel may return ids and distances the caller never converts, and
        a lexical channel's raw BM25 has no ceiling. Neither is fusion's problem."""
        fused = rrf([("vectors", _hits("vectors", "xy"))])
        assert [r.key for r in fused] == ["x", "y"]

    def test_rank_one_in_two_channels_beats_rank_one_in_one(self):
        fused = rrf(
            [
                ("assets", _hits("assets", ["both", "solo-a"])),
                ("segments", _hits("segments", ["both", "solo-b"])),
            ]
        )
        assert fused[0].key == "both"
        assert fused[0].matched_by == ("assets", "segments")


class TestTheOrderingIsTotalAndReproducible:
    def test_identical_inputs_fuse_identically(self):
        channels = [
            ("assets", _hits("assets", "abc")),
            ("segments", _hits("segments", "cbd")),
        ]
        assert [r.key for r in rrf(channels)] == [r.key for r in rrf(channels)]

    def test_ties_break_on_channel_order_then_position(self):
        """Two rows with the same fused score must still have a defined order.

        Without it, paging could show a row on page 1 and again on page 2 — the same
        class of bug as a non-unique sort tiebreak.
        """
        fused = rrf(
            [
                ("assets", _hits("assets", ["a"])),
                ("segments", _hits("segments", ["b"])),
            ]
        )
        assert [r.key for r in fused] == ["a", "b"]
        assert fused[0].score == pytest.approx(fused[1].score)

    def test_channel_order_is_honoured_not_dict_order(self):
        """Fusing in completion order would make two identical requests differ."""
        forward = rrf([("a", _hits("a", ["x"])), ("b", _hits("b", ["y"]))])
        reverse = rrf([("b", _hits("b", ["y"])), ("a", _hits("a", ["x"]))])
        assert [r.key for r in forward] == ["x", "y"]
        assert [r.key for r in reverse] == ["y", "x"]


class TestWeightsActInRankSpace:
    def test_a_heavier_channel_lifts_its_rows(self):
        base = rrf([("a", _hits("a", ["x"])), ("b", _hits("b", ["y"]))])
        assert [r.key for r in base] == ["x", "y"]
        weighted = rrf(
            [("a", _hits("a", ["x"])), ("b", _hits("b", ["y"]))],
            weights={"b": 5.0},
        )
        assert [r.key for r in weighted] == ["y", "x"]

    def test_an_unweighted_channel_weighs_one(self):
        fused = rrf([("a", _hits("a", ["x"]))], weights={"other": 9.0})
        assert fused[0].score == pytest.approx(1.0 / (DEFAULT_RRF_K + 1))

    def test_weighting_is_immune_to_score_scale(self):
        """A weight in SCORE space would be the `document_kind_weights` mistake again,
        one layer up: its effect would depend on the magnitudes it landed beside."""
        a = _hits("a", ["x"], scores=[0.001])
        b = _hits("b", ["y"], scores=[5000.0])
        fused = rrf([("a", a), ("b", b)], weights={"a": 3.0})
        assert fused[0].key == "x"


class TestRrfKIsAParameter:
    def test_the_default_is_sixty_but_it_is_configurable(self):
        assert DEFAULT_RRF_K == 60
        shallow = rrf([("a", _hits("a", "abcde"))], rrf_k=1)
        flat = rrf([("a", _hits("a", "abcde"))], rrf_k=1000)
        # A large k flattens the curve, so the gap between adjacent ranks shrinks.
        shallow_gap = shallow[0].score - shallow[1].score
        flat_gap = flat[0].score - flat[1].score
        assert shallow_gap > flat_gap

    @pytest.mark.parametrize("bad", [0, -1, -60])
    def test_a_non_positive_k_is_refused(self, bad):
        """It would divide by zero at the top rank or go negative, which silently
        INVERTS the ordering rather than failing."""
        with pytest.raises(ValueError, match="rrf_k must be positive"):
            rrf([("a", _hits("a", ["x"]))], rrf_k=bad)

    def test_ranks_must_be_one_based(self):
        with pytest.raises(ValueError, match="1-based"):
            rrf([("a", [ChannelHit(key="x", rank=0)])])


class TestProvenance:
    def test_every_row_names_the_channels_that_found_it(self):
        """A hybrid score is otherwise unfalsifiable — this is the field that makes a
        first tuning pass possible."""
        fused = rrf(
            [
                ("assets", _hits("assets", ["shared", "asset-only"])),
                ("segments", _hits("segments", ["shared"])),
            ]
        )
        by_key = {r.key: r for r in fused}
        assert by_key["shared"].matched_by == ("assets", "segments")
        assert by_key["asset-only"].matched_by == ("assets",)

    def test_per_channel_ranks_are_reported(self):
        fused = rrf(
            [
                ("assets", _hits("assets", ["x", "y"])),
                ("segments", _hits("segments", ["y", "x"])),
            ]
        )
        by_key = {r.key: r for r in fused}
        assert by_key["x"].ranks == {"assets": 1, "segments": 2}
        assert by_key["y"].ranks == {"assets": 2, "segments": 1}

    def test_the_plan_entry_is_serializable(self):
        entry = rrf([("a", _hits("a", ["x"]))])[0].as_plan_entry()
        assert entry["matchedBy"] == ["a"]
        assert entry["ranks"] == {"a": 1}


class TestDepthBound:
    def test_depth_truncates_the_fused_list(self):
        fused = rrf([("a", _hits("a", "abcdefgh"))], depth=3)
        assert len(fused) == 3

    def test_no_depth_returns_everything(self):
        assert len(rrf([("a", _hits("a", "abcdefgh"))])) == 8


class TestTheJoinKey:
    def test_a_segment_joins_on_its_interval_not_its_id(self):
        """Channels sit at DIFFERENT GRAINS — a transcript unit is a speaker turn, a
        vector is a clip, a visual segment is a shot — so no per-channel id can match
        across them. The interval is what makes them combinable.
        """
        transcript = {
            "document_kind": "segment",
            "asset_id": "a-1",
            "start_ms": 1000,
            "end_ms": 5000,
            "segment_id": "seg-transcript",
        }
        vector_clip = {
            "document_kind": "segment",
            "asset_id": "a-1",
            "start_ms": 1000,
            "end_ms": 5000,
            "segment_id": "seg-clip",
        }
        assert join_key(transcript) == join_key(vector_clip)
        assert join_key(transcript) != transcript["segment_id"]

    def test_the_same_interval_on_a_different_asset_does_not_join(self):
        a = {"document_kind": "segment", "asset_id": "a-1", "start_ms": 0, "end_ms": 1}
        b = {"document_kind": "segment", "asset_id": "a-2", "start_ms": 0, "end_ms": 1}
        assert join_key(a) != join_key(b)

    def test_an_asset_joins_on_its_own_id(self):
        assert join_key({"document_kind": "asset", "asset_id": "a-1"}) == ("asset", "a-1")

    def test_an_entity_joins_on_its_own_id(self):
        assert join_key({"document_kind": "entity", "entity_id": "e-1"}) == ("entity", "e-1")

    def test_an_asset_and_a_segment_of_it_never_collide(self):
        """They are different ROWS — the fusion unit is the row, never the asset."""
        asset = {"document_kind": "asset", "asset_id": "a-1"}
        segment = {
            "document_kind": "segment",
            "asset_id": "a-1",
            "start_ms": 0,
            "end_ms": 1,
        }
        assert join_key(asset) != join_key(segment)

    def test_an_interval_less_segment_stays_its_own_row(self):
        """Falling back to its own id keeps it in the result set rather than silently
        colliding with every other interval-less segment of the same asset."""
        a = {"document_kind": "segment", "asset_id": "a-1", "segment_id": "s-1"}
        b = {"document_kind": "segment", "asset_id": "a-1", "segment_id": "s-2"}
        assert join_key(a) != join_key(b)

    def test_two_clip_moments_of_one_asset_do_not_collide(self):
        """The regression that made per-segment semantic results silently impossible.

        A vector lane's clip row is an ``asset`` document that retrieval gave an interval.
        Its ``document_kind`` CANNOT be rewritten to ``segment`` — the page re-fetches rows
        by ``PROJECTION_FOR_KIND[document_kind]`` and a clip has no document in
        ``segment`` — so keying on the kind alone mapped every clip of one asset to
        ``("asset", asset_id)``.

        The effect was invisible: a search split into one row per moment was re-collapsed
        to one row per asset at fusion, and the surplus rows became duplicate-key hits that
        RRF summed into a single entry. Retrieval, merging and the per-asset cap all
        reported the right numbers; only the fused output was wrong.

        The key is therefore driven by the interval a row HAS, not the kind it claims.
        """
        first = {
            "document_kind": "asset",
            "asset_id": "a-1",
            "doc_id": "a-1",
            "start_ms": 0,
            "end_ms": 5000,
        }
        second = {
            "document_kind": "asset",
            "asset_id": "a-1",
            "doc_id": "a-1",
            "start_ms": 5000,
            "end_ms": 10000,
        }

        assert join_key(first) != join_key(second)
        assert join_key(first) == ("asset", "a-1", 0, 5000)

    def test_an_asset_row_with_no_interval_is_unchanged(self):
        """The additive guarantee. A plain lexical asset row carries no interval, so it
        still joins on its id and every lexical lane fuses exactly as before."""
        assert join_key({"document_kind": "asset", "asset_id": "a-1"}) == ("asset", "a-1")

    def test_a_clip_and_a_transcript_segment_at_one_instant_stay_separate(self):
        """``kind`` stays in the key on purpose.

        Both are real rows covering the same instant, and they render from DIFFERENT
        projections — the clip from ``asset``, the segment from ``segment``.
        Fusing them into one row would leave whichever lost unable to be fetched back at
        all, so agreement between the two lanes has to show up as two rows rather than as a
        collision.
        """
        clip = {
            "document_kind": "asset",
            "asset_id": "a-1",
            "start_ms": 0,
            "end_ms": 5000,
        }
        segment = {
            "document_kind": "segment",
            "asset_id": "a-1",
            "segment_id": "s-1",
            "start_ms": 0,
            "end_ms": 5000,
        }

        assert join_key(clip) != join_key(segment)

    def test_differently_grained_channels_fuse_onto_one_row(self):
        """End to end: a transcript hit and a clip-vector hit covering the same moment
        become ONE fused row that names both channels."""
        moment = {"document_kind": "segment", "asset_id": "a", "start_ms": 0, "end_ms": 900}
        fused = rrf(
            [
                ("segments", hits_from_documents("segments", [moment])),
                ("vectors", hits_from_documents("vectors", [dict(moment)])),
            ]
        )
        assert len(fused) == 1
        assert fused[0].matched_by == ("segments", "vectors")


class TestHitsFromDocuments:
    def test_rank_comes_from_position_not_from_a_field(self):
        """So a channel cannot mis-report its own ordering."""
        docs = [
            {"document_kind": "asset", "asset_id": "a", "rank": 99},
            {"document_kind": "asset", "asset_id": "b", "rank": 1},
        ]
        hits = hits_from_documents("assets", docs)
        assert [h.rank for h in hits] == [1, 2]

    def test_scores_are_attached_when_supplied(self):
        docs = [{"document_kind": "asset", "asset_id": "a"}]
        assert hits_from_documents("assets", docs, scores=[4.2])[0].score == 4.2

    def test_documents_are_carried_through_fusion(self):
        docs = [{"document_kind": "asset", "asset_id": "a", "title": "T"}]
        fused = rrf([("assets", hits_from_documents("assets", docs))])
        assert fused[0].document is not None
        assert fused[0].document["title"] == "T"


class TestNormalizationUsesTheTheoreticalRange:
    def test_the_theoretical_ceiling_makes_a_score_independent_of_its_neighbours(self):
        """Observed-batch min-max is query-batch dependent, so the same document
        normalizes differently depending on what else came back — which reorders rows
        BETWEEN PAGES. That is a pagination correctness bug."""
        alone = normalize_scores(
            [5.0], strategy=Normalization.THEORETICAL_MIN_MAX, theoretical_max=10.0
        )
        crowded = normalize_scores(
            [5.0, 9.9, 0.1],
            strategy=Normalization.THEORETICAL_MIN_MAX,
            theoretical_max=10.0,
        )
        assert alone[0] == pytest.approx(crowded[0])

    def test_without_a_ceiling_it_falls_back_to_the_observed_maximum(self):
        """A raw BM25 score has no ceiling, so the fallback is what makes the channel
        usable at all — at the cost of the cross-page stability above."""
        assert normalize_scores(
            [2.0, 4.0], strategy=Normalization.THEORETICAL_MIN_MAX
        ) == pytest.approx([0.5, 1.0])

    def test_l2_normalizes_by_magnitude(self):
        out = normalize_scores([3.0, 4.0], strategy=Normalization.L2)
        assert out == pytest.approx([0.6, 0.8])

    def test_all_zero_scores_do_not_divide_by_zero(self):
        assert normalize_scores([0.0, 0.0], strategy=Normalization.L2) == [0.0, 0.0]
        assert normalize_scores(
            [0.0], strategy=Normalization.THEORETICAL_MIN_MAX, theoretical_max=0.0
        ) == [0.0]

    def test_empty_is_empty(self):
        assert normalize_scores([], strategy=Normalization.L2) == []


class TestConvexCombinationIsImplementedButNotSelected:
    def test_it_combines_normalized_scores(self):
        fused = convex_combination(
            [
                ("a", _hits("a", ["x", "y"], scores=[10.0, 1.0])),
                ("b", _hits("b", ["y", "x"], scores=[10.0, 1.0])),
            ],
            theoretical_maxima={"a": 10.0, "b": 10.0},
        )
        assert {r.key for r in fused} == {"x", "y"}
        assert fused[0].score == pytest.approx(fused[1].score)

    def test_a_weight_shifts_the_blend(self):
        fused = convex_combination(
            [
                ("a", _hits("a", ["x", "y"], scores=[10.0, 1.0])),
                ("b", _hits("b", ["y", "x"], scores=[10.0, 1.0])),
            ],
            weights={"a": 3.0},
            theoretical_maxima={"a": 10.0, "b": 10.0},
        )
        assert fused[0].key == "x"

    def test_a_row_missing_from_a_channel_contributes_zero_not_exclusion(self):
        """Excluding it would make the combination a strict INTERSECTION, so a row found
        decisively by one channel and not at all by another would rank below a row both
        found weakly — the opposite of what a weighted blend is for."""
        fused = convex_combination(
            [
                ("a", _hits("a", ["strong"], scores=[10.0])),
                ("b", _hits("b", ["weak"], scores=[0.1])),
            ],
            theoretical_maxima={"a": 10.0, "b": 10.0},
        )
        assert [r.key for r in fused] == ["strong", "weak"]

    @pytest.mark.parametrize("how", list(Combination))
    def test_every_combination_mode_produces_an_ordering(self, how):
        fused = convex_combination(
            [
                ("a", _hits("a", ["x", "y"], scores=[9.0, 2.0])),
                ("b", _hits("b", ["x"], scores=[9.0])),
            ],
            combination=how,
            theoretical_maxima={"a": 10.0, "b": 10.0},
        )
        assert [r.key for r in fused] == ["x", "y"]

    def test_the_strategy_enum_names_both_paths(self):
        """RRF ships; the convex combination is the target state. Both are named so
        adopting the second is a profile edit rather than a rewrite."""
        assert {s.value for s in FusionStrategy} == {"rrf", "convex_combination"}
