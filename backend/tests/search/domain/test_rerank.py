"""The rerank stage's effect on an ordering, and what it reports.

Pure, so every property here is checkable without a model: what rerank may change, what it
must not, where an unscored row goes, and whether the reported deltas match the returned order.

"""

from __future__ import annotations

import pytest
from domain.rerank import (
    RERANK_NOT_ATTEMPTED,
    RerankSkipReason,
    apply_rerank,
    rerank_skipped,
)

MODEL = "mdl-rerank-1"


def _rows(count: int) -> list[dict]:
    return [{"doc_id": f"d{i}"} for i in range(count)]


def _ids(rows) -> list[str]:
    return [r["doc_id"] for r in rows]


class TestRerankChangesOrderAndNothingElse:
    def test_it_reorders_by_score(self):
        outcome = apply_rerank(_rows(3), scores={0: 0.1, 1: 0.9, 2: 0.5}, depth=3, model_ref=MODEL)
        assert _ids(outcome.rows) == ["d1", "d2", "d0"]

    def test_the_row_set_is_unchanged(self):
        """Acceptance criterion 1. Rerank sits after every stage that decides membership
        precisely because it does not touch membership — which is also what lets a failure
        fall back to the fused order instead of failing the request."""
        rows = _rows(5)
        outcome = apply_rerank(rows, scores={0: 0.1, 4: 0.9}, depth=5, model_ref=MODEL)
        assert sorted(_ids(outcome.rows)) == sorted(_ids(rows))
        assert len(outcome.rows) == len(rows)

    def test_a_higher_score_wins_regardless_of_fused_position(self):
        outcome = apply_rerank(
            _rows(4), scores={0: 0.1, 1: 0.2, 2: 0.3, 3: 0.99}, depth=4, model_ref=MODEL
        )
        assert _ids(outcome.rows)[0] == "d3"


class TestOnlyTheWindowIsReordered:
    def test_rows_past_the_depth_keep_their_fused_order(self):
        outcome = apply_rerank(_rows(6), scores={0: 0.1, 1: 0.2, 2: 0.9}, depth=3, model_ref=MODEL)
        assert _ids(outcome.rows)[3:] == ["d3", "d4", "d5"]

    def test_a_row_past_the_depth_never_enters_the_window(self):
        """Sorting the whole set by a score only the window has would put an unscored row at
        an arbitrary position — and a score for row 5 that the model never saw is not a score
        at all."""
        outcome = apply_rerank(_rows(6), scores={0: 0.1, 5: 0.99}, depth=3, model_ref=MODEL)
        assert _ids(outcome.rows)[:3] == ["d0", "d1", "d2"]

    def test_the_reported_reach_is_the_window_not_the_configured_depth(self):
        """A set shorter than the depth is reranked to its end. Reporting the configured depth
        would claim rows that do not exist were considered."""
        outcome = apply_rerank(_rows(2), scores={0: 0.5}, depth=100, model_ref=MODEL)
        assert outcome.stage["depth"] == 100
        assert outcome.stage["rerankedThrough"] == 2

    def test_depth_below_one_raises(self):
        with pytest.raises(ValueError, match="depth"):
            apply_rerank(_rows(2), scores={}, depth=0, model_ref=MODEL)


class TestAnUnscoredRowKeepsItsPlace:
    def test_scored_rows_lead_unscored_ones(self):
        """Giving an unscored row a default score would make the renderer's silence look like
        the model's judgement."""
        outcome = apply_rerank(_rows(4), scores={2: 0.5, 3: 0.9}, depth=4, model_ref=MODEL)
        assert _ids(outcome.rows) == ["d3", "d2", "d0", "d1"]

    def test_unscored_rows_hold_their_fused_order_among_themselves(self):
        outcome = apply_rerank(_rows(4), scores={1: 0.9}, depth=4, model_ref=MODEL)
        assert _ids(outcome.rows) == ["d1", "d0", "d2", "d3"]

    def test_no_row_is_dropped_for_being_unscored(self):
        """Dropping it would make rerank change the row SET, which is the one thing the stage
        is placed where it is in order not to do."""
        outcome = apply_rerank(_rows(4), scores={}, depth=4, model_ref=MODEL)
        assert _ids(outcome.rows) == ["d0", "d1", "d2", "d3"]

    def test_an_all_unscored_window_is_the_fused_order_exactly(self):
        rows = _rows(5)
        outcome = apply_rerank(rows, scores={}, depth=5, model_ref=MODEL)
        assert _ids(outcome.rows) == _ids(rows)
        assert outcome.stage["positionDeltas"] == []


class TestTheOrderingIsTotal:
    def test_two_equal_scores_keep_their_fused_order(self):
        """Otherwise two identical requests paginate differently, which is a correctness bug
        rather than a quality one."""
        outcome = apply_rerank(_rows(3), scores={0: 0.5, 1: 0.5, 2: 0.5}, depth=3, model_ref=MODEL)
        assert _ids(outcome.rows) == ["d0", "d1", "d2"]

    def test_the_same_input_reranks_identically_twice(self):
        scores = {0: 0.2, 1: 0.8, 2: 0.8, 3: 0.1}
        first = apply_rerank(_rows(4), scores=scores, depth=4, model_ref=MODEL)
        second = apply_rerank(_rows(4), scores=scores, depth=4, model_ref=MODEL)
        assert _ids(first.rows) == _ids(second.rows)


class TestThePositionDeltasReconcileWithTheOrder:
    def test_every_delta_matches_where_the_row_actually_landed(self):
        """Acceptance criterion 4. A cross-encoder score does not decompose into field boosts,
        so the explanation IS the move — and a move that does not match the page is a fiction
        dressed as an explanation."""
        outcome = apply_rerank(
            _rows(5), scores={0: 0.1, 1: 0.2, 2: 0.3, 3: 0.4, 4: 0.5}, depth=5, model_ref=MODEL
        )
        landed = {doc_id: position + 1 for position, doc_id in enumerate(_ids(outcome.rows))}
        for delta in outcome.stage["positionDeltas"]:
            assert landed[delta["id"]] == delta["to"]

    def test_a_row_that_did_not_move_gets_no_delta(self):
        """Reporting a no-op move would bury the real ones: the plan's job is to make the
        interesting change findable."""
        outcome = apply_rerank(_rows(3), scores={0: 0.9, 1: 0.5, 2: 0.1}, depth=3, model_ref=MODEL)
        assert outcome.stage["positionDeltas"] == []

    def test_positions_are_one_based(self):
        """These are positions a person reads off a page. The sentence the plan exists for is
        "reranked from #14 to #2"."""
        outcome = apply_rerank(_rows(2), scores={0: 0.1, 1: 0.9}, depth=2, model_ref=MODEL)
        assert outcome.stage["positionDeltas"] == [
            {"id": "d1", "from": 2, "to": 1},
            {"id": "d0", "from": 1, "to": 2},
        ]

    def test_the_stage_names_the_model_that_produced_the_order(self):
        """Without it "reranked from #14 to #2" has no subject, and two profiles pointing at
        different models are indistinguishable in the response."""
        outcome = apply_rerank(_rows(2), scores={0: 0.9}, depth=2, model_ref=MODEL)
        assert outcome.stage["model"] == MODEL

    def test_the_row_identity_can_be_supplied(self):
        rows = [{"id": "x"}, {"id": "y"}]
        outcome = apply_rerank(
            rows, scores={0: 0.1, 1: 0.9}, depth=2, model_ref=MODEL, row_id=lambda r: r["id"]
        )
        assert outcome.stage["positionDeltas"][0]["id"] == "y"

    def test_elapsed_time_is_reported_when_measured(self):
        outcome = apply_rerank(_rows(2), scores={0: 0.9}, depth=2, model_ref=MODEL, elapsed_ms=412)
        assert outcome.stage["elapsedMs"] == 412

    def test_elapsed_time_is_omitted_rather_than_zero_when_unmeasured(self):
        """A reported 0 ms would claim the stage was instant."""
        outcome = apply_rerank(_rows(2), scores={0: 0.9}, depth=2, model_ref=MODEL)
        assert "elapsedMs" not in outcome.stage


class TestASkipIsNamedAndSurvivable:
    def test_a_skip_leaves_the_ordering_untouched(self):
        rows = _rows(4)
        outcome = rerank_skipped(
            rows, requested=True, reason=RerankSkipReason.TIMED_OUT, detail="over budget"
        )
        assert _ids(outcome.rows) == _ids(rows)
        assert outcome.applied is False

    def test_a_requested_skip_carries_a_failure_reason(self):
        outcome = rerank_skipped(_rows(1), requested=True, reason=RerankSkipReason.MODEL_ERROR)
        assert outcome.failure_reason == RerankSkipReason.MODEL_ERROR
        assert outcome.stage == {
            "requested": True,
            "applied": False,
            "reason": RerankSkipReason.MODEL_ERROR,
        }

    def test_an_unrequested_skip_is_not_a_degradation(self):
        """A profile that does not enable reranking is not degraded. Reporting it as one would
        put a permanent warning on every search a tenant runs with the shipped defaults."""
        outcome = rerank_skipped(_rows(1), requested=False, reason=RerankSkipReason.NOT_ENABLED)
        assert outcome.failure_reason is None
        assert outcome.stage["requested"] is False

    def test_the_not_attempted_block_is_a_constant_not_an_absent_key(self):
        """A reader cannot tell an absent block from a forgotten one, and "was rerank on?" is
        the first question anyone debugging relevance asks."""
        assert RERANK_NOT_ATTEMPTED == {
            "requested": False,
            "applied": False,
            "reason": RerankSkipReason.NOT_ENABLED,
        }

    @pytest.mark.parametrize(
        "reason",
        [
            RerankSkipReason.NOT_ENABLED,
            RerankSkipReason.NOT_RELEVANCE_SORT,
            RerankSkipReason.TIMED_OUT,
            RerankSkipReason.MODEL_ERROR,
            RerankSkipReason.NO_RENDERABLE_ROWS,
        ],
    )
    def test_every_reason_is_a_distinct_named_string(self, reason):
        """Five different remedies: edit the profile, change the sort, look at latency, look at
        the provider, look at the data. One reason for all of them would send an operator to
        the wrong place four times out of five."""
        assert isinstance(reason, str) and reason.startswith("rerank")
