"""Tests for the offline ranking-evaluation metrics.

The metrics are checked against hand-computed textbook values rather than against
themselves, because a self-consistent wrong implementation is exactly what an eval
harness must not be: it would produce confident numbers that justify a ranking
change on evidence that does not exist.

The heaviest emphasis is on the ``None`` returns. Those are the design, not an edge
case — see the module docstring of ``domain.evaluation``.
"""

from __future__ import annotations

import math

import pytest
from domain.channel_weighting import resolve_channel_weights
from domain.evaluation import (
    FusedComparison,
    OrderingDelta,
    compare_orderings,
    dcg,
    fuse,
    ndcg_at_k,
    reciprocal_rank,
    replay_query,
    summarize,
)
from domain.fusion import ChannelHit
from domain.profile import ChannelKind, SearchChannel


class TestDcgAgainstHandComputedValues:
    def test_the_standard_graded_formulation(self):
        """``(2**rel - 1) / log2(position + 1)``, 1-based positions.

        Pinned to an arithmetic expression rather than a literal so the assertion
        states the formula it is checking.
        """
        judgments = {"a": 3, "b": 2, "c": 3}
        expected = 7 / 1 + 3 / math.log2(3) + 7 / 2
        assert dcg(["a", "b", "c"], judgments, k=3) == pytest.approx(expected)

    def test_k_truncates(self):
        judgments = {"a": 1, "b": 1}
        assert dcg(["a", "b"], judgments, k=1) == pytest.approx(1.0)

    def test_an_unjudged_key_earns_no_credit_but_still_consumes_its_position(self):
        judgments = {"b": 1}
        # `b` sits at position 2, so it is discounted by log2(3) — the unjudged `a`
        # above it is not skipped over.
        assert dcg(["a", "b"], judgments, k=2) == pytest.approx(1 / math.log2(3))

    def test_zero_relevance_contributes_nothing(self):
        assert dcg(["a"], {"a": 0}, k=1) == 0.0

    def test_negative_relevance_is_refused(self):
        # A negative grade would subtract from the gain and could produce a negative
        # nDCG, which has no meaning and would silently rank a run below "empty".
        with pytest.raises(ValueError, match="relevance must be >= 0"):
            dcg(["a"], {"a": -1}, k=1)

    @pytest.mark.parametrize("bad_k", [0, -1])
    def test_non_positive_k_is_refused(self, bad_k):
        with pytest.raises(ValueError, match="k must be positive"):
            dcg(["a"], {"a": 1}, k=bad_k)


class TestNdcg:
    def test_it_matches_the_hand_computed_ratio(self):
        judgments = {"a": 3, "b": 2, "c": 3}
        actual = 7 / 1 + 3 / math.log2(3) + 7 / 2
        ideal = 7 / 1 + 7 / math.log2(3) + 3 / 2
        assert ndcg_at_k(["a", "b", "c"], judgments, k=3) == pytest.approx(actual / ideal)

    def test_the_ideal_ordering_scores_exactly_one(self):
        judgments = {"a": 3, "b": 2, "c": 3}
        assert ndcg_at_k(["a", "c", "b"], judgments, k=3) == pytest.approx(1.0)

    def test_the_ideal_is_built_from_the_judgments_not_from_the_run(self):
        """A run that retrieved only one of three relevant documents must not score 1.0.

        If the ideal were computed from the retrieved set, any ordering of whatever
        was returned would look perfect, and the metric would be unable to see a
        recall failure at all — the most important thing it needs to catch.
        """
        judgments = {"a": 3, "b": 3, "c": 3}
        score = ndcg_at_k(["a"], judgments, k=3)
        assert score is not None
        assert score < 0.5

    def test_a_run_that_missed_every_relevant_document_scores_a_real_zero(self):
        # NOT None: the question was answerable and the answer was "none of them".
        assert ndcg_at_k(["y", "z"], {"a": 3}, k=2) == 0.0


class TestTheUnscoreableCasesReturnNone:
    """The core design. A float here would be a confident lie."""

    def test_no_judgments_at_all_is_none_not_zero(self):
        assert ndcg_at_k(["a", "b"], {}, k=10) is None

    def test_judgments_that_are_all_zero_are_none_not_zero(self):
        """0/0. Says something about the corpus, not the ranker.

        Every ranker scores identically on such a query. 0.0 would blame the ranker
        and 1.0 would credit it; both would be read as a comparison that happened.
        """
        assert ndcg_at_k(["a", "b"], {"a": 0, "b": 0}, k=10) is None

    def test_reciprocal_rank_is_none_when_nothing_is_judged_relevant(self):
        assert reciprocal_rank(["a"], {}) is None
        assert reciprocal_rank(["a"], {"a": 0}) is None

    def test_reciprocal_rank_is_zero_when_relevant_exists_but_was_not_retrieved(self):
        assert reciprocal_rank(["y", "z"], {"a": 1}) == 0.0

    def test_reciprocal_rank_finds_the_first_relevant_position(self):
        assert reciprocal_rank(["x", "y", "a"], {"a": 1}) == pytest.approx(1 / 3)

    def test_a_gain_needs_both_sides_and_is_none_otherwise(self):
        """A one-sided comparison is not a gain.

        Treating the missing side as 0.0 would turn "we could not score the baseline"
        into "the baseline scored nothing", i.e. into evidence FOR the candidate.
        """
        assert (
            FusedComparison(
                query="q",
                baseline_keys=(),
                candidate_keys=(),
                delta=compare_orderings([], [], k=5),
                baseline_ndcg=None,
                candidate_ndcg=0.8,
            ).ndcg_gain
            is None
        )

    def test_a_gain_is_computed_when_both_sides_are_scored(self):
        assert FusedComparison(
            query="q",
            baseline_keys=(),
            candidate_keys=(),
            delta=compare_orderings([], [], k=5),
            baseline_ndcg=0.5,
            candidate_ndcg=0.8,
        ).ndcg_gain == pytest.approx(0.3)


class TestOrderingDivergence:
    """Judgment-free, so this is the part that runs today."""

    def test_an_identical_ordering_is_inert(self):
        delta = compare_orderings(["a", "b", "c"], ["a", "b", "c"], k=3)
        assert delta.top_k_overlap == 1.0
        assert delta.mean_displacement == 0.0
        assert delta.max_displacement == 0
        assert delta.top_result_changed is False
        assert delta.is_inert is True

    def test_a_reordering_of_the_same_set_is_not_inert(self):
        """Same set, different order. Overlap alone would call this identical.

        This is why `is_inert` requires zero displacement too: a change that swaps
        positions 1 and 2 is highly visible and has full set overlap.
        """
        delta = compare_orderings(["a", "b"], ["b", "a"], k=2)
        assert delta.top_k_overlap == 1.0
        assert delta.mean_displacement == 1.0
        assert delta.top_result_changed is True
        assert delta.is_inert is False

    def test_displacement_is_measured_over_the_full_orderings_not_the_top_k(self):
        """A key that fell from 2 to 12 moved 10 places, not "left the top 10"."""
        baseline = ["a", "target"] + [f"f{i}" for i in range(20)]
        candidate = (
            ["a"] + [f"f{i}" for i in range(10)] + ["target"] + [f"f{i}" for i in range(10, 20)]
        )
        delta = compare_orderings(baseline, candidate, k=5)
        assert delta.max_displacement == 10
        assert "target" in delta.left_top_k

    def test_entry_and_exit_are_reported_separately(self):
        delta = compare_orderings(["a", "b"], ["a", "c"], k=2)
        assert delta.entered_top_k == ("c",)
        assert delta.left_top_k == ("b",)

    def test_overlap_divides_by_the_shorter_top_k_not_by_k(self):
        """3 of 3 shared with k=10 is complete agreement, not 0.3.

        Dividing by k would make every short result set look like violent
        disagreement, which is the common case for a narrow query and would swamp
        the aggregate.
        """
        delta = compare_orderings(["a", "b", "c"], ["a", "b", "c"], k=10)
        assert delta.top_k_overlap == 1.0

    def test_disjoint_orderings_do_not_raise(self):
        delta = compare_orderings(["a"], ["z"], k=5)
        assert delta.top_k_overlap == 0.0
        assert delta.mean_displacement == 0.0  # no shared keys to displace
        assert delta.top_result_changed is True

    def test_two_empty_orderings_agree_rather_than_maximally_disagree(self):
        """A query returning nothing under both weightings was UNAFFECTED.

        Scoring it 0.0 overlap would report the emptiest queries as the most violently
        changed, and would drag the aggregate `meanTopKOverlap` down as though the
        router had rewritten results that do not exist.
        """
        delta = compare_orderings([], [], k=5)
        assert delta.top_k_overlap == 1.0
        assert delta.top_result_changed is False
        assert delta.is_inert is True

    def test_one_empty_side_is_total_disagreement(self):
        """Returning results where the baseline returned none is a maximal change."""
        assert compare_orderings([], ["a"], k=5).top_k_overlap == 0.0
        assert compare_orderings(["a"], [], k=5).top_k_overlap == 0.0
        assert compare_orderings([], ["a"], k=5).top_result_changed is True

    @pytest.mark.parametrize("bad_k", [0, -1])
    def test_non_positive_k_is_refused(self, bad_k):
        with pytest.raises(ValueError, match="k must be positive"):
            compare_orderings(["a"], ["a"], k=bad_k)


class TestFuseUsesTheRealRrf:
    def test_weights_change_the_ordering_through_the_real_fusion(self):
        """The harness must score the ranker the service runs.

        Driving the real `rrf` is the whole contract of `fuse`; if it drifted to a
        local reimplementation the harness would still produce numbers, and they
        would be about nothing.
        """
        channels = [
            ("visual", [ChannelHit(key="v1", rank=1), ChannelHit(key="v2", rank=2)]),
            ("meta", [ChannelHit(key="m1", rank=1), ChannelHit(key="m2", rank=2)]),
        ]
        even = [row.key for row in fuse(channels, None)]
        visual_heavy = [row.key for row in fuse(channels, {"visual": 5.0, "meta": 0.2})]
        assert even == ["v1", "m1", "v2", "m2"]
        assert visual_heavy == ["v1", "v2", "m1", "m2"]

    def test_a_document_every_channel_retrieved_resists_reweighting(self):
        """Weighted RRF cannot demote a document that every channel found.

        Its contribution is the SUM over channels, so it collects weight from the
        down-weighted channel and the up-weighted one alike. Pinned because it
        predicts which queries the harness will report as inert: the router moves
        consensus results least, so a corpus where the channels agree will show small
        divergence no matter how confident the routing was. Reading that as "the
        router is not working" would be the wrong conclusion.
        """
        channels = [
            ("visual", [ChannelHit(key="v1", rank=1), ChannelHit(key="shared", rank=2)]),
            ("meta", [ChannelHit(key="m1", rank=1), ChannelHit(key="shared", rank=2)]),
        ]
        for weights in (None, {"visual": 5.0, "meta": 0.2}, {"visual": 0.2, "meta": 5.0}):
            assert [row.key for row in fuse(channels, weights)][0] == "shared"

    def test_it_threads_depth(self):
        channels = [("a", [ChannelHit(key=f"k{i}", rank=i) for i in range(1, 6)])]
        assert len(fuse(channels, None, depth=2)) == 2

    def test_the_real_weight_resolver_feeds_it(self):
        """End to end over the two production components, no mocks.

        `resolve_channel_weights` rescales to mean 1.0, so its output is not the
        router's raw numbers; feeding `rrf` anything else would score a weighting
        the service never applies.
        """
        weighting = resolve_channel_weights(
            channel_ids=["visual", "meta"],
            profile_weights={"visual": 1.0, "meta": 1.0},
            router_weights={"visual": 0.9, "meta": 0.1},
        )
        assert weighting.source == "router"
        channels = [
            ("visual", [ChannelHit(key="v1", rank=1)]),
            ("meta", [ChannelHit(key="m1", rank=1)]),
        ]
        assert [row.key for row in fuse(channels, weighting.weights)] == ["v1", "m1"]


class TestSummarize:
    @staticmethod
    def _comparison(query: str, *, base=None, cand=None, keys=("a", "b")) -> FusedComparison:
        return FusedComparison(
            query=query,
            baseline_keys=tuple(keys),
            candidate_keys=tuple(keys),
            delta=compare_orderings(list(keys), list(keys), k=10),
            baseline_ndcg=base,
            candidate_ndcg=cand,
        )

    def test_an_empty_run_says_so(self):
        assert summarize([])["queries"] == 0

    def test_an_unjudged_run_refuses_to_give_a_verdict(self):
        """The most important assertion in this file.

        A harness that reported `meanNdcgGain: 0.0` for an unjudged run would read as
        "measured, no difference" — which would justify enabling the router on
        evidence that was never collected.
        """
        summary = summarize([self._comparison("q1"), self._comparison("q2")])
        assert "meanNdcgGain" not in summary
        assert summary["judgedQueries"] == 0
        assert summary["unjudgedQueries"] == 2
        assert "NOT SCORED" in summary["verdict"]
        assert "Do not enable on this evidence" in summary["verdict"]

    def test_divergence_is_reported_even_when_quality_is_not(self):
        """The half that is always available must still be reported."""
        summary = summarize([self._comparison("q1")])
        assert summary["meanTopKOverlap"] == 1.0
        assert summary["inertQueries"] == 1

    def test_judged_means_are_taken_over_the_judged_subset_only(self):
        summary = summarize(
            [
                self._comparison("judged", base=0.4, cand=0.6),
                self._comparison("unjudged"),
            ]
        )
        assert summary["judgedQueries"] == 1
        assert summary["meanNdcgGain"] == pytest.approx(0.2)
        assert summary["meanCandidateNdcg"] == pytest.approx(0.6)
        assert "PARTIAL" in summary["verdict"]

    def test_improvements_and_regressions_are_counted_separately(self):
        """A mean alone hides a change that helps half the queries and wrecks the rest."""
        summary = summarize(
            [
                self._comparison("up", base=0.2, cand=0.9),
                self._comparison("down", base=0.9, cand=0.2),
                self._comparison("flat", base=0.5, cand=0.5),
            ]
        )
        assert (summary["improved"], summary["regressed"], summary["unchanged"]) == (1, 1, 1)
        assert summary["meanNdcgGain"] == pytest.approx(0.0)

    def test_a_fully_judged_run_gets_no_caveat(self):
        summary = summarize([self._comparison("q", base=0.4, cand=0.5)])
        assert "verdict" not in summary


class TestOrderingDeltaIsFrozen:
    def test_a_measured_delta_cannot_be_edited_after_the_fact(self):
        delta = OrderingDelta(
            k=10,
            top_k_overlap=1.0,
            mean_displacement=0.0,
            max_displacement=0,
            top_result_changed=False,
        )
        with pytest.raises(AttributeError):
            delta.top_k_overlap = 0.0  # type: ignore[misc]


class TestReplayQuery:
    """The entry point. Drives modality mapping -> weight resolution -> rrf, unmocked."""

    @staticmethod
    def _visual() -> SearchChannel:
        return SearchChannel(
            channel_id="visual",
            projection="asset",
            kind=ChannelKind.VECTOR,
            representation_ids=("visual",),
        )

    @staticmethod
    def _meta() -> SearchChannel:
        return SearchChannel(channel_id="meta", projection="asset")

    def _channels(self):
        return [
            ("visual", [ChannelHit(key="v1", rank=1), ChannelHit(key="v2", rank=2)]),
            ("meta", [ChannelHit(key="m1", rank=1), ChannelHit(key="m2", rank=2)]),
        ]

    def test_a_confident_visual_route_lifts_the_visual_channel(self):
        result = replay_query(
            "a wide shot of a red car",
            channels=self._channels(),
            fusing_channels=[self._visual(), self._meta()],
            profile_weights={"visual": 1.0, "meta": 1.0},
            router_modality_weights={
                "visual": 0.7,
                "audio": 0.1,
                "transcription": 0.1,
                "metadata": 0.1,
            },
        )
        assert result.context["weightSource"] == "router"
        assert result.candidate_keys[:2] == ("v1", "v2")
        assert result.baseline_keys == ("v1", "m1", "v2", "m2")
        assert result.delta.is_inert is False

    def test_no_router_answer_reproduces_the_baseline_exactly(self):
        """The harness self-check: scoring the baseline against itself must be inert.

        If this were ever non-inert, the two sides would differ by something other than
        the weighting — a different code path, a different normalisation — and every
        delta the harness reported would include that artifact.
        """
        result = replay_query(
            "anything",
            channels=self._channels(),
            fusing_channels=[self._visual(), self._meta()],
            profile_weights={"visual": 3.0, "meta": 0.5},
            router_modality_weights=None,
        )
        assert result.baseline_keys == result.candidate_keys
        assert result.delta.is_inert is True
        assert result.context["weightSource"] == "profile"

    def test_both_sides_are_resolved_through_the_same_production_resolver(self):
        """Symmetry claim, made observable.

        The baseline must be `resolve_channel_weights(router_weights=None)` — exactly
        what the service computes with `consult_on_query` off — not raw profile
        weights. Asserting the reported source is what makes this falsifiable: a
        bypassed baseline has no source to report.

        Note what this canNOT be tested by: comparing orderings. The resolver rescales
        to a mean of 1.0, a uniform factor, and RRF score is linear in weights — so
        raw and rescaled profile weights always fuse to the SAME ordering. An
        ordering-based assertion here would be unfalsifiable, which an earlier version
        of this test was until a mutation proved it.
        """
        result = replay_query(
            "q",
            channels=self._channels(),
            fusing_channels=[self._visual(), self._meta()],
            profile_weights={"visual": 3.0, "meta": 0.5},
            router_modality_weights=None,
        )
        assert result.context["baselineWeightSource"] == "profile"
        assert result.context["baselineChannelWeights"] == {"visual": 3.0, "meta": 0.5}

    def test_an_unweighted_profile_reports_even_not_profile(self):
        """The resolver distinguishes "tuned" from "never tuned"; the harness keeps it.

        A run whose baseline was `even` is a much weaker comparison than one against a
        tuned profile — the router is being measured against no opinion at all.
        """
        result = replay_query(
            "q",
            channels=self._channels(),
            fusing_channels=[self._visual(), self._meta()],
            profile_weights=None,
            router_modality_weights=None,
        )
        assert result.context["baselineWeightSource"] == "even"

    def test_scores_are_none_without_judgments(self):
        result = replay_query(
            "q",
            channels=self._channels(),
            fusing_channels=[self._visual(), self._meta()],
            profile_weights=None,
            router_modality_weights={"visual": 0.9},
        )
        assert result.baseline_ndcg is None
        assert result.candidate_ndcg is None
        assert result.ndcg_gain is None
        # ...but divergence is still measured.
        assert result.delta.top_k_overlap == 1.0

    def test_judgments_produce_a_real_gain(self):
        result = replay_query(
            "a wide shot of a red car",
            channels=self._channels(),
            fusing_channels=[self._visual(), self._meta()],
            profile_weights={"visual": 1.0, "meta": 1.0},
            router_modality_weights={"visual": 0.7, "metadata": 0.1},
            judgments={"v1": 3, "v2": 2},
            k=4,
        )
        assert result.candidate_ndcg is not None
        assert result.baseline_ndcg is not None
        # The router pulled both relevant docs to the top, so it must not be worse.
        assert result.ndcg_gain is not None
        assert result.ndcg_gain > 0

    def test_an_unmappable_channel_degrades_rather_than_being_dropped(self):
        """A channel whose modality cannot be derived weighs 1.0 and is REPORTED.

        The degradation code in the context is what stops a lookup gap from being
        invisible in a scored run — the numbers would still compute, over a channel
        set that was silently neutralised.
        """
        mystery = SearchChannel(channel_id="mystery", projection="unknown-projection")
        result = replay_query(
            "q",
            channels=[("mystery", [ChannelHit(key="x", rank=1)]), *self._channels()],
            fusing_channels=[mystery, self._visual(), self._meta()],
            profile_weights=None,
            router_modality_weights={"visual": 0.9, "metadata": 0.1},
        )
        assert result.context["degradations"]
        assert "mystery" in result.context["channelWeights"]

    def test_the_context_carries_the_reasoning_for_a_surprising_row(self):
        result = replay_query(
            "q",
            channels=self._channels(),
            fusing_channels=[self._visual(), self._meta()],
            profile_weights=None,
            router_modality_weights={"visual": 0.9},
            reasoning="looks like a visual query",
        )
        assert result.context["reasoning"] == "looks like a visual query"

    def test_a_run_of_replays_summarizes_without_a_verdict(self):
        """End to end: replay several queries, aggregate, and get the honest refusal."""
        comparisons = [
            replay_query(
                q,
                channels=self._channels(),
                fusing_channels=[self._visual(), self._meta()],
                profile_weights=None,
                router_modality_weights=weights,
            )
            for q, weights in [
                ("visual one", {"visual": 0.9, "metadata": 0.1}),
                ("metadata one", {"visual": 0.1, "metadata": 0.9}),
            ]
        ]
        summary = summarize(comparisons)
        assert summary["queries"] == 2
        assert summary["judgedQueries"] == 0
        assert "NOT SCORED" in summary["verdict"]
