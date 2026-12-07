"""Tests for run-spec parsing.

Almost every test here asserts a REFUSAL. That is the point of the module: a spec
that parses *almost* correctly is the worst input to a ranking evaluation, because it
produces confident numbers about a fusion that never happened. Each rejection below
corresponds to a way a hand-written spec could quietly describe a different run than
its author meant.
"""

from __future__ import annotations

import json
import pathlib

import pytest
from domain.eval_run import (
    DEFAULT_K,
    SPEC_VERSION,
    RunSpecError,
    judgment_coverage,
    parse_run,
    query_from_captured_plan,
    score_run,
)

FIXTURE = (
    pathlib.Path(__file__).resolve().parents[2] / "search" / "fixtures" / "intent_router_run.json"
)


def _spec(**overrides):
    """A minimal valid spec, with overrides applied at the top level."""
    spec = {
        "version": SPEC_VERSION,
        "queries": [
            {
                "query": "a red car",
                "profileWeights": {"vec": 1.0, "lex": 1.0},
                "routerModalityWeights": {"visual": 0.8, "metadata": 0.2},
                "channels": [
                    {
                        "channelId": "vec",
                        "kind": "vector",
                        "projection": "asset",
                        "representationIds": ["visual"],
                        "hits": ["a", "b"],
                    },
                    {
                        "channelId": "lex",
                        "kind": "lexical",
                        "projection": "asset",
                        "hits": ["c", "a"],
                    },
                ],
            }
        ],
    }
    spec.update(overrides)
    return spec


def _query(**overrides):
    spec = _spec()
    spec["queries"][0].update(overrides)
    return spec


class TestTheHappyPath:
    def test_it_parses(self):
        run = parse_run(_spec())
        assert run.k == DEFAULT_K
        assert len(run.queries) == 1
        assert run.queries[0].query == "a red car"

    def test_rank_comes_from_list_position(self):
        """Not from a field. A `rank` key would be a second source of truth for the
        order the list already expresses, and the two could disagree."""
        run = parse_run(_spec())
        _cid, hits = run.queries[0].channels[0]
        assert [(h.key, h.rank) for h in hits] == [("a", 1), ("b", 2)]

    def test_channel_order_is_preserved(self):
        """`rrf` documents that channel order decides tie-breaks, so reordering the
        spec's channels here would silently change the result."""
        run = parse_run(_spec())
        assert [cid for cid, _ in run.queries[0].channels] == ["vec", "lex"]

    def test_a_hit_may_carry_a_score(self):
        spec = _query(
            channels=[
                {
                    "channelId": "vec",
                    "kind": "vector",
                    "projection": "asset",
                    "hits": [{"key": "a", "score": 0.9}, {"key": "b"}],
                },
                {"channelId": "lex", "projection": "asset", "hits": ["c"]},
            ]
        )
        run = parse_run(spec)
        _cid, hits = run.queries[0].channels[0]
        assert hits[0].score == pytest.approx(0.9)
        assert hits[1].score is None

    def test_kind_defaults_to_lexical(self):
        spec = _query(
            channels=[
                {"channelId": "one", "projection": "asset", "hits": ["a"]},
                {"channelId": "two", "projection": "segment", "hits": ["b"]},
            ]
        )
        assert parse_run(spec).queries[0].fusing_channels[0].kind.value == "lexical"

    def test_an_empty_hit_list_is_legal(self):
        """A channel that retrieved nothing is a real recording.

        Dropping it would change the fusion — and, more subtly, would change what
        `channel_weights_from_modalities` is asked to weight.
        """
        spec = _query(
            channels=[
                {"channelId": "vec", "projection": "asset", "hits": []},
                {"channelId": "lex", "projection": "asset", "hits": ["a"]},
            ]
        )
        assert parse_run(spec).queries[0].channels[0][1] == ()

    def test_it_scores_through_the_production_path(self):
        comparisons = score_run(parse_run(_spec()))
        assert len(comparisons) == 1
        assert comparisons[0].context["weightSource"] == "router"
        assert comparisons[0].context["baselineWeightSource"] == "profile"


class TestVersionIsMandatory:
    def test_a_missing_version_is_refused(self):
        spec = _spec()
        del spec["version"]
        with pytest.raises(RunSpecError, match="version must be"):
            parse_run(spec)

    def test_a_stale_version_is_refused(self):
        """Scoring an old layout under current semantics gives irreproducible numbers."""
        with pytest.raises(RunSpecError, match="version must be"):
            parse_run(_spec(version=SPEC_VERSION - 1))


class TestUnknownKeysAreRefused:
    """A typo'd key would otherwise be ignored, scoring a run missing that input."""

    def test_at_the_top_level(self):
        with pytest.raises(RunSpecError, match="unknown key"):
            parse_run(_spec(queries_typo=[]))

    def test_on_a_query(self):
        with pytest.raises(RunSpecError, match="unknown key"):
            parse_run(_query(judgements={"a": 1}))  # British spelling; real trap

    def test_on_a_channel(self):
        spec = _query(
            channels=[
                {
                    "channelId": "vec",
                    "projection": "asset",
                    "hits": ["a"],
                    "representationIDs": ["visual"],
                },
                {"channelId": "lex", "projection": "asset", "hits": ["b"]},
            ]
        )
        with pytest.raises(RunSpecError, match="unknown key"):
            parse_run(spec)

    def test_on_a_hit(self):
        spec = _query(
            channels=[
                {
                    "channelId": "vec",
                    "projection": "asset",
                    "hits": [{"key": "a", "rank": 1}],
                },
                {"channelId": "lex", "projection": "asset", "hits": ["b"]},
            ]
        )
        with pytest.raises(RunSpecError, match="unknown key"):
            parse_run(spec)


class TestStructuralRefusals:
    def test_an_empty_query_list(self):
        with pytest.raises(RunSpecError, match="non-empty `queries`"):
            parse_run(_spec(queries=[]))

    def test_a_query_with_no_channels(self):
        with pytest.raises(RunSpecError, match="non-empty list"):
            parse_run(_query(channels=[]))

    def test_a_blank_query_string(self):
        with pytest.raises(RunSpecError, match="non-empty string"):
            parse_run(_query(query="   "))

    def test_a_channel_without_a_projection(self):
        """Modality mapping derives from the projection for a lexical channel, so an
        absent one silently makes the channel unmappable and neutrally weighted."""
        spec = _query(channels=[{"channelId": "vec", "hits": ["a"]}])
        with pytest.raises(RunSpecError, match="projection must be"):
            parse_run(spec)

    def test_an_unrecognised_channel_kind(self):
        spec = _query(
            channels=[{"channelId": "vec", "projection": "asset", "kind": "magic", "hits": ["a"]}]
        )
        with pytest.raises(RunSpecError, match="kind must be one of"):
            parse_run(spec)

    def test_a_duplicate_channel_id_in_one_query(self):
        spec = _query(
            channels=[
                {"channelId": "same", "projection": "asset", "hits": ["a"]},
                {"channelId": "same", "projection": "segment", "hits": ["b"]},
            ]
        )
        with pytest.raises(RunSpecError, match="repeats channelId"):
            parse_run(spec)

    def test_a_duplicate_key_within_one_channel(self):
        """A channel cannot rank one document twice; fusion would count it twice."""
        spec = _query(
            channels=[
                {"channelId": "vec", "projection": "asset", "hits": ["a", "a"]},
                {"channelId": "lex", "projection": "asset", "hits": ["b"]},
            ]
        )
        with pytest.raises(RunSpecError, match="repeats key"):
            parse_run(spec)

    def test_a_duplicate_query_in_the_run(self):
        """A repeat is counted twice in every aggregate, silently weighting it double."""
        spec = _spec()
        spec["queries"] = [spec["queries"][0], dict(spec["queries"][0])]
        with pytest.raises(RunSpecError, match="repeats quer"):
            parse_run(spec)

    @pytest.mark.parametrize("bad_k", [0, -1, "5", True])
    def test_a_non_positive_or_non_int_k(self, bad_k):
        with pytest.raises(RunSpecError, match="k must be a positive int"):
            parse_run(_spec(k=bad_k))

    def test_a_hit_with_no_key(self):
        spec = _query(
            channels=[{"channelId": "vec", "projection": "asset", "hits": [{"score": 1.0}]}]
        )
        with pytest.raises(RunSpecError, match="has no key"):
            parse_run(spec)


class TestNumericRefusals:
    def test_a_non_numeric_weight(self):
        with pytest.raises(RunSpecError, match="must be a number"):
            parse_run(_query(profileWeights={"vec": "heavy"}))

    def test_a_boolean_weight(self):
        """`True` is an int in Python and would read as the weight 1.0 — a plausible
        value the spec never stated."""
        with pytest.raises(RunSpecError, match="must be a number"):
            parse_run(_query(routerModalityWeights={"visual": True}))

    def test_a_negative_judgment(self):
        """0 already means 'judged not relevant'; a negative grade has no meaning and
        would let a run score below empty."""
        with pytest.raises(RunSpecError, match="negative"):
            parse_run(_query(judgments={"a": -1}))

    def test_a_non_numeric_judgment(self):
        with pytest.raises(RunSpecError, match="must be a number"):
            parse_run(_query(judgments={"a": "very"}))


class TestJudgmentCoverage:
    def test_it_reports_the_unjudged_run_honestly(self):
        coverage = judgment_coverage(parse_run(_spec()))
        assert coverage == {
            "queries": 1,
            "judged": 0,
            "unjudged": 1,
            "judgedQueryTexts": [],
        }

    def test_all_zero_judgments_do_not_count_as_judged(self):
        """Consistent with `ndcg_at_k` returning None for them: an all-zero query
        cannot distinguish two rankers, so counting it as coverage would overstate
        how much of the run is actually measurable."""
        coverage = judgment_coverage(parse_run(_query(judgments={"a": 0, "b": 0})))
        assert coverage["judged"] == 0

    def test_a_judged_query_is_named(self):
        coverage = judgment_coverage(parse_run(_query(judgments={"a": 2})))
        assert coverage["judged"] == 1
        assert coverage["judgedQueryTexts"] == ["a red car"]


class TestTheCommittedFixture:
    """The example spec must stay valid, and must stay honest about being synthetic."""

    def test_it_parses_and_scores(self):
        run = parse_run(json.loads(FIXTURE.read_text()))
        comparisons = score_run(run)
        assert len(comparisons) == len(run.queries)

    def test_it_says_it_is_synthetic(self):
        """Its numbers must never be mistaken for a measurement of Media Lake."""
        notes = parse_run(json.loads(FIXTURE.read_text())).notes
        assert "SYNTHETIC" in notes
        assert "not a measurement" in notes

    def test_it_covers_both_judged_and_unjudged_queries(self):
        """So the report exercises the PARTIAL verdict path, not just one branch."""
        coverage = judgment_coverage(parse_run(json.loads(FIXTURE.read_text())))
        assert coverage["judged"] > 0
        assert coverage["unjudged"] > 0

    def test_it_contains_an_inert_query(self):
        """The consensus case is worth keeping in the example: it shows that a
        confident route can still move nothing, which is a finding rather than a bug."""
        comparisons = score_run(parse_run(json.loads(FIXTURE.read_text())))
        assert any(c.delta.is_inert for c in comparisons)


class TestQueryFromCapturedPlan:
    """Turning a captured plan into a run-spec query.

    The subtle one is the baseline: `fusion.channelWeights` reports what was USED, so on
    a routed page it holds the ROUTER's weights. Reading it as the profile's static
    tuning would compare the router against itself and report every query as inert — a
    result that looks like a finding.
    """

    @staticmethod
    def _plan(**fusion_overrides):
        fusion = {"weightSource": "profile", "channelWeights": {"vec": 1.5, "lex": 0.5}}
        fusion.update(fusion_overrides)
        return {
            "channelRanks": [
                {
                    "channelId": "vec",
                    "kind": "vector",
                    "projection": "asset",
                    "representationIds": ["visual"],
                    "rankedKeys": ["asset|a1", "asset|a2"],
                },
                {
                    "channelId": "lex",
                    "kind": "lexical",
                    "projection": "asset",
                    "representationIds": [],
                    "rankedKeys": ["asset|a3", "asset|a1"],
                },
            ],
            "fusion": fusion,
        }

    def test_it_produces_a_query_that_parses(self):
        query = query_from_captured_plan("a red car", self._plan())
        run = parse_run({"version": SPEC_VERSION, "queries": [query]})
        assert run.queries[0].query == "a red car"

    def test_the_channel_facts_and_order_survive(self):
        query = query_from_captured_plan("q", self._plan())
        assert [c["channelId"] for c in query["channels"]] == ["vec", "lex"]
        assert query["channels"][0]["representationIds"] == ["visual"]
        assert query["channels"][0]["kind"] == "vector"

    def test_ranked_keys_become_hits_in_order(self):
        query = query_from_captured_plan("q", self._plan())
        assert query["channels"][0]["hits"] == ["asset|a1", "asset|a2"]

    def test_an_unrouted_page_yields_the_profile_weights_as_the_baseline(self):
        query = query_from_captured_plan("q", self._plan())
        assert query["profileWeights"] == {"vec": 1.5, "lex": 0.5}
        assert "routerModalityWeights" not in query

    def test_a_ROUTED_page_does_not_report_its_weights_as_the_baseline(self):
        """The trap. `channelWeights` on a routed page IS the router's answer.

        Copying it into `profileWeights` would score the router against itself: the
        baseline and the candidate would use the same numbers, every query would come
        out inert, and the run would read as "the router changes nothing".
        """
        query = query_from_captured_plan(
            "q",
            self._plan(
                weightSource="router",
                router={"modalityWeights": {"visual": 0.8}, "reasoning": "looks visual"},
            ),
        )
        assert "profileWeights" not in query
        assert query["routerModalityWeights"] == {"visual": 0.8}
        assert query["routerReasoning"] == "looks visual"

    def test_judgments_are_attached_only_when_supplied(self):
        assert "judgments" not in query_from_captured_plan("q", self._plan())
        with_judgments = query_from_captured_plan("q", self._plan(), judgments={"asset|a1": 3})
        assert with_judgments["judgments"] == {"asset|a1": 3}

    def test_a_plan_without_capture_names_the_flag_to_set(self):
        """Rather than yielding a spec with no channels, which parse_run would reject
        with a message that never mentions why the data is missing."""
        with pytest.raises(RunSpecError, match="SEARCH_PLAN_CHANNEL_RANKS"):
            query_from_captured_plan("q", {"fusion": {}})

    def test_an_empty_channel_ranks_list_is_also_refused(self):
        with pytest.raises(RunSpecError, match="capture was not enabled"):
            query_from_captured_plan("q", {"channelRanks": [], "fusion": {}})

    def test_a_captured_query_scores_end_to_end(self):
        query = query_from_captured_plan(
            "q",
            self._plan(
                weightSource="router",
                router={"modalityWeights": {"visual": 0.9, "metadata": 0.1}},
            ),
        )
        comparison = score_run(parse_run({"version": SPEC_VERSION, "queries": [query]}))[0]
        assert comparison.context["weightSource"] == "router"


class TestCapturedScoresRideAlong:
    """`rankedScores` lets a replay score the convex path too."""

    def _plan(self, scores):
        return {
            "channelRanks": [
                {
                    "channelId": "lex",
                    "kind": "lexical",
                    "projection": "asset",
                    "representationIds": [],
                    "rankedKeys": ["asset|a1", "asset|a2"],
                    **({"rankedScores": scores} if scores is not None else {}),
                }
            ],
            "fusion": {"weightSource": "profile"},
        }

    def test_scores_are_zipped_onto_the_hits(self):
        query = query_from_captured_plan("q", self._plan([12.5, 3.0]))
        assert query["channels"][0]["hits"] == [
            {"key": "asset|a1", "score": 12.5},
            {"key": "asset|a2", "score": 3.0},
        ]
        run = parse_run({"version": SPEC_VERSION, "queries": [query]})
        assert [h.score for h in run.queries[0].channels[0][1]] == [12.5, 3.0]

    def test_a_capture_without_scores_replays_as_bare_keys(self):
        query = query_from_captured_plan("q", self._plan(None))
        assert query["channels"][0]["hits"] == ["asset|a1", "asset|a2"]

    def test_a_missing_score_leaves_that_hit_bare(self):
        query = query_from_captured_plan("q", self._plan([None, 3.0]))
        assert query["channels"][0]["hits"] == ["asset|a1", {"key": "asset|a2", "score": 3.0}]

    def test_a_length_mismatch_is_not_trusted(self):
        query = query_from_captured_plan("q", self._plan([1.0]))
        assert query["channels"][0]["hits"] == ["asset|a1", "asset|a2"]


class TestQueryClass:
    """`queryClass` labels a query for per-class reporting."""

    def _spec(self, **extra):
        return {
            "version": SPEC_VERSION,
            "queries": [
                {
                    "query": "q",
                    "channels": [
                        {
                            "channelId": "lex",
                            "kind": "lexical",
                            "projection": "asset",
                            "representationIds": [],
                            "hits": ["asset|a1"],
                        }
                    ],
                    **extra,
                }
            ],
        }

    def test_it_is_optional_and_carried(self):
        assert parse_run(self._spec()).queries[0].query_class is None
        assert parse_run(self._spec(queryClass="identifier")).queries[0].query_class == "identifier"

    def test_an_empty_class_is_refused(self):
        with pytest.raises(RunSpecError, match="queryClass"):
            parse_run(self._spec(queryClass=""))


class TestServedFactsAndPinning:
    """The run records what was served and is one configuration."""

    def _q(self, **extra):
        return {
            "query": "q",
            "channels": [
                {
                    "channelId": "v",
                    "kind": "vector",
                    "projection": "asset",
                    "representationIds": ["text"],
                    "modalities": ["video"],
                    "hits": ["asset|a1"],
                }
            ],
            **extra,
        }

    def test_served_facts_and_modalities_parse(self):
        run = parse_run(
            {
                "version": SPEC_VERSION,
                "profileRevision": 3,
                "queries": [
                    self._q(
                        servedWeights={"v": 1.0},
                        servedKeys=["asset|a1"],
                        rrfK=60,
                        fusionDepth=300,
                        weightSource="router",
                        routingMode="replace",
                        profileRevision=3,
                    )
                ],
            }
        )
        q = run.queries[0]
        assert q.fusing_channels[0].modalities == ("video",)
        assert q.served_weights == {"v": 1.0} and q.served_keys == ("asset|a1",)
        assert (q.rrf_k, q.fusion_depth, q.profile_revision) == (60, 300, 3)

    def test_a_query_from_another_revision_is_refused(self):
        with pytest.raises(RunSpecError, match="profile revision"):
            parse_run(
                {
                    "version": SPEC_VERSION,
                    "profileRevision": 3,
                    "queries": [self._q(profileRevision=2)],
                }
            )
