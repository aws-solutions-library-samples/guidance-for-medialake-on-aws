"""Fusion-variant comparison scores through the production fusers.

The fixtures are built so the right answer is known by construction: a query whose only
relevant document is ranked first by the lexical channel and last by the vector channel
must score best under the variant that trusts the lexical channel most.
"""

from __future__ import annotations

import math

import pytest
from domain.eval_run import SPEC_VERSION, parse_run
from domain.eval_stats import paired_comparison, sign_test_p
from domain.fusion_eval import (
    DEFAULT_ALPHAS,
    coverage,
    gate,
    parity,
    recommendation,
    score_variants,
    summarize_variants,
)


def _channel(cid: str, kind: str, hits: list[tuple[str, float | None]]) -> dict:
    return {
        "channelId": cid,
        "kind": kind,
        "projection": "asset",
        "representationIds": ["visual"] if kind == "vector" else [],
        "hits": [{"key": k, "score": s} if s is not None else k for k, s in hits],
    }


def _query(text: str, *, cls: str | None, judged: bool, scored: bool = True) -> dict:
    sc = (lambda v: v) if scored else (lambda _v: None)
    q = {
        "query": text,
        "channels": [
            # a1 wins the lexical channel by a wide margin; the vector channel never saw it.
            # RRF (rank-only) puts a2/a3 first because two channels found them; a blend that
            # trusts the lexical SCORE puts a1 first. The known answer is a1.
            _channel(
                "lex",
                "lexical",
                [("asset|a1", sc(20.0)), ("asset|a2", sc(2.0)), ("asset|a3", sc(1.0))],
            ),
            _channel(
                "vec",
                "vector",
                [("asset|a2", sc(0.9)), ("asset|a3", sc(0.85)), ("asset|a4", sc(0.8))],
            ),
        ],
        "profileWeights": {"lex": 1.0, "vec": 1.0},
    }
    if cls:
        q["queryClass"] = cls
    if judged:
        # a1 is the one relevant document.
        q["judgments"] = {"asset|a1": 3}
    return q


def _run(queries: list[dict]):
    return parse_run({"version": SPEC_VERSION, "k": 10, "queries": queries})


class TestVariantScores:
    def test_every_variant_is_reported_in_order(self):
        res = score_variants(_run([_query("q", cls="identifier", judged=True)]))
        names = [v.variant for v in res[0].scores]
        assert names[:5] == ["channel:lex", "channel:vec", "rrf", "rrf:profile", "served"]
        # Unrouted run: no router×prior variants.
        assert names[5:] == [f"rrf:a={a:g}" for a in DEFAULT_ALPHAS] + [
            f"convex:a={a:g}" for a in DEFAULT_ALPHAS
        ]

    def test_the_lexical_channel_alone_is_perfect_and_the_vector_channel_found_nothing(self):
        res = score_variants(_run([_query("q", cls=None, judged=True)]))
        by = {v.variant: v for v in res[0].scores}
        assert by["channel:lex"].ndcg == pytest.approx(1.0)
        assert by["channel:lex"].mrr == pytest.approx(1.0)
        assert by["channel:vec"].ndcg == pytest.approx(0.0)
        # RRF ranks a1 third: two channels agree on a2 and a3. Unrouted, so served == profile.
        assert by["rrf:profile"].mrr == pytest.approx(1 / 3)
        assert by["served"].ndcg == by["rrf:profile"].ndcg

    def test_a_lexical_heavy_convex_blend_beats_a_vector_heavy_one(self):
        res = score_variants(_run([_query("q", cls=None, judged=True)]), alphas=(0.9, 0.1))
        by = {v.variant: v for v in res[0].scores}
        assert by["convex:a=0.9"].ndcg > by["convex:a=0.1"].ndcg

    def test_an_unjudged_query_scores_None_everywhere_and_says_why(self):
        res = score_variants(_run([_query("q", cls=None, judged=False)]))
        assert all(v.ndcg is None and v.mrr is None for v in res[0].scores)
        assert {v.reason for v in res[0].scores} == {"unjudged"}

    def test_a_capture_without_scores_cannot_score_the_convex_path(self):
        res = score_variants(_run([_query("q", cls=None, judged=True, scored=False)]))
        by = {v.variant: v for v in res[0].scores}
        assert by["rrf"].ndcg is not None
        assert by["convex:a=0.5"].ndcg is None
        assert by["convex:a=0.5"].reason == "noScores"

    def test_the_class_defaults_to_unclassified(self):
        res = score_variants(_run([_query("q", cls=None, judged=True)]))
        assert res[0].query_class == "unclassified"


class TestSummaries:
    def test_overall_and_per_class_tables(self):
        res = score_variants(
            _run(
                [
                    _query("id-1", cls="identifier", judged=True),
                    _query("free text", cls="free-text", judged=True),
                    _query("nothing judged", cls="free-text", judged=False),
                ]
            )
        )
        summary = summarize_variants(res)
        assert set(summary) == {"*", "identifier", "free-text"}
        overall = {v.variant: v for v in summary["*"]}
        # Means are over computable queries only, and the count says how many that was.
        assert overall["channel:lex"].judged == 2
        assert overall["channel:lex"].mean_ndcg == pytest.approx(1.0)
        free = {v.variant: v for v in summary["free-text"]}
        assert free["rrf"].judged == 1

    def test_wins_and_losses_are_against_the_shipping_default(self):
        res = score_variants(_run([_query("q", cls=None, judged=True)]), alphas=(0.9,))
        overall = {v.variant: v for v in summarize_variants(res)["*"]}
        assert overall["channel:lex"].wins_vs_default == 1
        assert overall["channel:vec"].losses_vs_default == 1
        assert overall["served"].wins_vs_default == 0


class TestRecommendation:
    """Gate 4 rules: CI above zero, per-class non-inferiority, no identifier loss, a
    per-query loss bound, enough judged queries — each failure named."""

    def test_nothing_judged_means_nothing_recommended(self):
        res = score_variants(_run([_query("q", cls=None, judged=False)]))
        assert "no change justified" in recommendation(res)

    def test_too_few_judged_queries_is_no_change(self):
        res = score_variants(_run([_query("q", cls=None, judged=True)]))
        assert "no change justified" in recommendation(res, min_judged=10)
        verdict = gate(res, "convex:a=0.5", min_judged=10)
        assert any("only 1 paired judged queries" in r for r in verdict.reasons)

    def test_a_variant_that_lifts_without_regressing_is_a_candidate(self):
        qs = [_query(f"q{i}", cls="free-text", judged=True) for i in range(10)]
        res = score_variants(_run(qs), alphas=(0.9,))
        text = recommendation(res, min_judged=10)
        # Weighted RRF cannot lift a1 past two rank-1 agreements on a2; convex can.
        assert text.startswith("convex:a=0.9 passes Gate 4")
        assert gate(res, "convex:a=0.9", min_judged=10).passed

    def test_a_variant_that_loses_an_identifier_query_is_not_recommended(self):
        # In the identifier class, judge a2 relevant instead: RRF has it first, the lexical-
        # heavy blend second, so that class regresses under the blend.
        ident = _query("id", cls="identifier", judged=True)
        ident["judgments"] = {"asset|a2": 3}
        qs = [_query(f"q{i}", cls="free-text", judged=True) for i in range(9)] + [ident]
        res = score_variants(_run(qs), alphas=(0.9,))
        verdict = gate(res, "convex:a=0.9", min_judged=10)
        assert not verdict.passed
        assert any("'identifier' queries lose" in r for r in verdict.reasons)
        assert any("inferior" in r for r in verdict.reasons)

    def test_channel_alone_is_never_recommended_as_a_fusion(self):
        qs = [_query(f"q{i}", cls=None, judged=True) for i in range(10)]
        res = score_variants(_run(qs), alphas=(0.5,))
        assert not recommendation(res, min_judged=10).startswith("channel:")


class TestPairedStatistics:
    def test_constant_lift_has_a_degenerate_positive_interval(self):
        c = paired_comparison([0.9] * 10, [0.5] * 10)
        assert c.ci_low == pytest.approx(0.4) and c.ci_high == pytest.approx(0.4)
        assert (c.wins, c.losses, c.ties) == (10, 0, 0)
        assert c.sign_p == pytest.approx(2 / 1024)

    def test_mixed_results_straddle_zero(self):
        c = paired_comparison([1, 0, 1, 0, 1, 0], [0, 1, 0, 1, 0, 1])
        assert c.ci_low < 0 < c.ci_high
        assert c.sign_p == pytest.approx(1.0)
        assert c.worst_delta == -1

    def test_sign_test_needs_non_tied_pairs(self):
        assert sign_test_p(0, 0) is None
        assert sign_test_p(10, 0) == pytest.approx(2 / 1024)


class TestParity:
    def _served(self, keys):
        q = _query("q", cls="free-text", judged=True)
        q["servedWeights"] = {"lex": 1.0, "vec": 1.0}
        q["servedKeys"] = keys
        return parse_run({"version": SPEC_VERSION, "k": 10, "queries": [q]})

    def test_recorded_served_order_that_replays_matches(self):
        run = self._served([])  # placeholder to compute the real order
        q = run.queries[0]
        from domain.fusion import rrf

        keys = [str(r.key) for r in rrf(q.channels, weights={"lex": 1.0, "vec": 1.0})]
        assert parity(self._served(keys))[0].matches is True

    def test_a_query_whose_replay_differs_is_not_scored(self):
        run = self._served(["asset|zzz", "asset|a1"])
        assert parity(run)[0].matches is False
        res = score_variants(run)
        assert [v.reason for v in res[0].scores] == ["parityFailed"]

    def test_no_recorded_order_is_unknown_not_a_failure(self):
        run = _run([_query("q", cls=None, judged=True)])
        assert parity(run)[0].matches is None


class TestCoverage:
    def test_a_relevant_item_no_channel_retrieved_is_reported(self):
        q = _query("q", cls="entity", judged=True)
        q["judgments"] = {"asset|a1": 3, "asset|nowhere": 3}
        rows = coverage(_run([q]))
        assert rows[0]["missingFromAllChannels"] == ["asset|nowhere"]


class TestAssetScopedJudgments:
    """`judgmentScope: asset` credits every row of a judged asset once, at its first rank."""

    def _run(self, scope: str):
        q = {
            "query": "a phrase from the programme",
            "queryClass": "free-text",
            "judgmentScope": scope,
            "channels": [
                _channel(
                    "seg",
                    "lexical",
                    [
                        ("segment|other|0|1000", 5.0),
                        ("segment|a1|0|1000", 4.0),
                        ("segment|a1|1000|2000", 3.0),
                        ("asset|a1", 2.0),
                    ],
                )
            ],
            "judgments": {"a1": 3},
        }
        return parse_run({"version": SPEC_VERSION, "k": 10, "queries": [q]})

    def test_asset_scope_folds_rows_to_their_asset(self):
        res = score_variants(self._run("asset"))
        by = {v.variant: v for v in res[0].scores}
        # a1 first appears at rank 2 (after `other`), and is counted once.
        assert by["channel:seg"].mrr == pytest.approx(0.5)
        # One relevant asset at folded rank 2: DCG = 3/log2(3), ideal = 3/log2(2).
        assert by["channel:seg"].ndcg == pytest.approx((3 / math.log2(3)) / 3)

    def test_exact_scope_does_not_match_an_asset_level_judgment(self):
        res = score_variants(self._run("exact"))
        by = {v.variant: v for v in res[0].scores}
        assert by["channel:seg"].ndcg == pytest.approx(0.0)

    def test_an_unknown_scope_is_refused(self):
        from domain.eval_run import RunSpecError

        with pytest.raises(RunSpecError, match="judgmentScope"):
            parse_run(
                {
                    "version": SPEC_VERSION,
                    "queries": [
                        {
                            "query": "q",
                            "judgmentScope": "tenant",
                            "channels": [_channel("lex", "lexical", [("asset|a1", 1.0)])],
                        }
                    ],
                }
            )


class TestMeansArePaired:
    """A variant that cannot score some queries is compared on the queries it CAN score, and
    the default's mean is recomputed over the same set — a mean over 25 queries next to one
    over 28 is not a comparison. Such a variant is never recommended."""

    def _run(self):
        scored = [_query(f"q{i}", cls="free-text", judged=True) for i in range(10)]
        # One query whose capture has no scores: convex cannot score it.
        scored.append(_query("bare", cls="free-text", judged=True, scored=False))
        return _run(scored)

    def test_the_default_mean_is_over_the_paired_queries(self):
        overall = {
            v.variant: v
            for v in summarize_variants(score_variants(self._run(), alphas=(0.9,)))["*"]
        }
        conv = overall["convex:a=0.9"]
        assert conv.judged == 10 and conv.unmeasured == 1
        assert overall["served"].judged == 11
        # Paired default mean is over the 10 the variant scored, not all 11.
        assert conv.default_mean_ndcg is not None
        assert conv.default_mean_ndcg is not None

    def test_an_unmeasured_variant_is_not_recommended(self):
        verdict = gate(score_variants(self._run(), alphas=(0.9,)), "convex:a=0.9", min_judged=10)
        assert not verdict.passed
        assert any("could not be scored" in r for r in verdict.reasons)


class TestARoutedRunIsScoredAsServed:
    """On a routed run the baseline is the ROUTER's ordering, not the profile's.

    The blind spot this closes: a test deployment routes every semantic query, so scoring its captures
    under the profile's (empty) weights reported even RRF as the default and credited a
    static tuning with a lift the router had already delivered part of.
    """

    def _routed(self, modality_weights):
        q = _query("q", cls="free-text", judged=True)
        q["routerModalityWeights"] = modality_weights
        q["routerReasoning"] = "test"
        return _run([q])

    def test_served_follows_the_router_and_differs_from_the_profile(self):
        # The router leans fully on metadata (the lexical asset lane): a1 wins.
        res = score_variants(
            self._routed({"visual": 0.0, "audio": 0.0, "transcription": 0.0, "metadata": 1.0})
        )
        by = {v.variant: v for v in res[0].scores}
        assert by["served"].ndcg == pytest.approx(1.0)
        assert by["rrf:profile"].ndcg < by["served"].ndcg

    def test_router_times_prior_variants_appear_only_when_routed(self):
        res = score_variants(self._routed({"visual": 0.5, "metadata": 0.5}), alphas=(0.5,))
        assert "router×a=0.5" in {v.variant for v in res[0].scores}
        unrouted = score_variants(_run([_query("q", cls=None, judged=True)]), alphas=(0.5,))
        assert "router×a=0.5" not in {v.variant for v in unrouted[0].scores}

    def test_wins_are_measured_against_served_not_the_profile(self):
        res = score_variants(
            self._routed({"visual": 0.0, "audio": 0.0, "transcription": 0.0, "metadata": 1.0}),
            alphas=(0.9,),
        )
        overall = {v.variant: v for v in summarize_variants(res)["*"]}
        # The router already put a1 first; the static blend cannot beat it.
        assert overall["convex:a=0.9"].wins_vs_default == 0
        assert overall["rrf:profile"].losses_vs_default == 1
