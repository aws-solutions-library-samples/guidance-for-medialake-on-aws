"""Offline scoring for a change to the fused ordering.

WHY THIS EXISTS, AND WHAT IT CANNOT DO
======================================

The intent router is a new input to ranking. Turning it on changes what users see,
and the only defensible way to make that decision is to look at a number first.
This module is that number — or, where the number is not available, it is the thing
that says so out loud instead of inventing one.

There are two questions, and they need to be kept apart because only one of them can
be answered from what this repository contains:

**"Does the router change the ordering, and how violently?"** — answerable today, with
no judged data and no AWS. :func:`compare_orderings` replays recorded per-channel
result sets through the REAL :func:`~domain.channel_weighting.resolve_channel_weights`
and :func:`~domain.fusion.rrf` under two weight sets and reports the divergence. This
is a prerequisite, not a verdict: an identical ordering means the feature is inert, and
a wildly different one means the risk is large. Neither says it is better.

**"Is the router's ordering BETTER?"** — NOT answerable here. nDCG and MRR require
relevance judgments (query → which documents are relevant, and how relevant), and this
repository has none. :func:`ndcg_at_k` and :func:`reciprocal_rank` are implemented and
tested so the gate is real the moment judgments exist, and they return ``None`` rather
than a number when the judgments needed to compute them are missing.

THE NONE RETURNS ARE THE POINT
------------------------------

Every metric here returns ``None`` for "not computable" and never a default. A missing
judgment set scoring ``0.0`` is the failure mode this module is built to avoid: ``0.0``
is a plausible reading — it means "ranked nothing relevant at the top" — so a harness
that returned it would report a confident verdict about a comparison it never made, and
the resulting decision would look evidence-based. ``None`` cannot be averaged, plotted,
or mistaken for evidence, which is exactly the property wanted.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .channel_weighting import resolve_channel_weights
from .fusion import ChannelHit, FusedRow, rrf
from .modality_mapping import channel_weights_from_modalities

if TYPE_CHECKING:  # pragma: no cover — import cycle avoidance, typing only
    from .profile import SearchChannel

__all__ = [
    "FusedComparison",
    "OrderingDelta",
    "RelevanceJudgments",
    "compare_orderings",
    "dcg",
    "fuse",
    "ndcg_at_k",
    "reciprocal_rank",
    "replay_query",
    "summarize",
]

#: query → {document key → graded relevance}. Relevance is >= 0; 0 means judged
#: NOT relevant, which is information, and an ABSENT key means never judged, which
#: is not. Keeping those distinct is what stops an unjudged corpus from scoring as a
#: uniformly irrelevant one.
RelevanceJudgments = Mapping[object, float]


def dcg(ranked_keys: Sequence[object], judgments: RelevanceJudgments, *, k: int) -> float:
    """Discounted cumulative gain over the first ``k`` positions.

    Gain is ``2**rel - 1`` and the discount is ``log2(position + 1)`` with 1-based
    positions — the standard graded formulation, so a value here is comparable to a
    published one rather than to this file only.

    An unjudged key contributes 0. That is not the same claim as
    :func:`ndcg_at_k` refusing to score an entirely unjudged run: a single unjudged
    document among judged ones genuinely earns no credit, whereas a run with no
    judged documents at all has no denominator and cannot be scored.
    """
    if k <= 0:
        raise ValueError(f"k must be positive, got {k}")
    total = 0.0
    for position, key in enumerate(ranked_keys[:k], start=1):
        relevance = judgments.get(key, 0.0)
        if relevance < 0:
            raise ValueError(f"relevance must be >= 0; {key!r} was judged {relevance}")
        if relevance:
            total += (2.0**relevance - 1.0) / math.log2(position + 1)
    return total


def ndcg_at_k(
    ranked_keys: Sequence[object], judgments: RelevanceJudgments, *, k: int
) -> float | None:
    """nDCG@k, or ``None`` when the run cannot be scored.

    Returns ``None`` in the two cases where a float would be a lie:

    * ``judgments`` is empty — nothing was judged, so there is no denominator.
    * every judgment is 0 — the ideal ranking scores 0, so the ratio is 0/0.
      This is the subtle one: a corpus judged and found to contain nothing relevant
      for this query says something about the CORPUS, not about the ranker, and
      any ranker would score identically. Reporting 0.0 would blame the ranker for
      it; reporting 1.0 would credit it for achieving nothing.

    Note what is NOT a ``None`` case: a run that retrieved none of the relevant
    documents scores a real 0.0, because the ideal exists and the run missed it.
    """
    if k <= 0:
        raise ValueError(f"k must be positive, got {k}")
    if not judgments:
        return None
    ideal_gains = sorted((rel for rel in judgments.values() if rel > 0), reverse=True)
    if not ideal_gains:
        return None
    ideal = dcg(list(range(len(ideal_gains))), dict(enumerate(ideal_gains)), k=k)
    if ideal == 0:  # pragma: no cover — implied by the ideal_gains guard above
        return None
    return dcg(ranked_keys, judgments, k=k) / ideal


def reciprocal_rank(ranked_keys: Sequence[object], judgments: RelevanceJudgments) -> float | None:
    """1/rank of the first relevant document, or ``None`` when unscoreable.

    ``None`` when nothing was judged relevant — see :func:`ndcg_at_k`. A run that
    retrieved no relevant document within the list scores a real ``0.0``: the
    question was answerable and the answer was "none of them".
    """
    if not judgments or not any(rel > 0 for rel in judgments.values()):
        return None
    for position, key in enumerate(ranked_keys, start=1):
        if judgments.get(key, 0.0) > 0:
            return 1.0 / position
    return 0.0


@dataclass(frozen=True)
class OrderingDelta:
    """How far a candidate ordering moved from a baseline.

    Judgment-free by construction: every field is computable from the two orderings
    alone, which is what makes this the part of the harness that runs today.
    """

    k: int
    #: |intersection| / k over the top k. 1.0 means the same set (possibly reordered).
    top_k_overlap: float
    #: Mean |Δposition| over keys present in BOTH full orderings. 0.0 means every
    #: shared key held its position.
    mean_displacement: float
    max_displacement: int
    #: Whether position 1 changed. Called out separately because it is the single
    #: most visible consequence of a ranking change.
    top_result_changed: bool
    #: Keys in the candidate's top k but not the baseline's, and vice versa.
    entered_top_k: tuple[object, ...] = ()
    left_top_k: tuple[object, ...] = ()

    @property
    def is_inert(self) -> bool:
        """Whether the candidate ordering is indistinguishable from the baseline.

        An inert change is a finding, not a non-result: it means the router ran, cost
        latency and money, and moved nothing — so enabling it would be all risk
        surface and no effect.
        """
        return (
            self.top_k_overlap == 1.0
            and self.mean_displacement == 0.0
            and not self.top_result_changed
        )


def compare_orderings(
    baseline: Sequence[object], candidate: Sequence[object], *, k: int = 10
) -> OrderingDelta:
    """Measure the divergence between two orderings of the same query.

    Args:
        baseline: The ordering shipped today — profile-weighted fusion.
        candidate: The ordering under evaluation — router-weighted fusion.
        k: The cutoff for set-overlap and entry/exit. Displacement is measured over
            the FULL orderings, not the top k: a key that fell from 8 to 40 has moved
            a great deal, and a top-k-only view would record it as merely "left".

    Never raises on disjoint or unequal-length input: two orderings of different
    depths is the normal case, since weighting changes which channel's tail survives.
    """
    if k <= 0:
        raise ValueError(f"k must be positive, got {k}")

    base_positions = {key: i for i, key in enumerate(baseline)}
    cand_positions = {key: i for i, key in enumerate(candidate)}
    shared = base_positions.keys() & cand_positions.keys()
    displacements = [abs(base_positions[key] - cand_positions[key]) for key in shared]

    base_top = list(baseline[:k])
    cand_top = list(candidate[:k])
    base_top_set = set(base_top)
    cand_top_set = set(cand_top)

    return OrderingDelta(
        k=k,
        # Divide by the size of the SMALLER top-k, not by k: with only 3 results,
        # 3 of 3 shared is complete agreement, and dividing by 10 would report 0.3
        # and read as violent disagreement.
        #
        # Two EMPTY top-ks agree completely — a query that returns nothing under both
        # weightings was unaffected by the reweighting. Scoring that 0.0 would report
        # the emptiest queries as the most violently changed, and in an aggregate the
        # zero-result queries would drag `meanTopKOverlap` down as if the router had
        # rewritten them.
        top_k_overlap=(
            len(base_top_set & cand_top_set) / min(len(base_top), len(cand_top))
            if base_top and cand_top
            else (1.0 if not base_top and not cand_top else 0.0)
        ),
        mean_displacement=(sum(displacements) / len(displacements) if displacements else 0.0),
        max_displacement=max(displacements, default=0),
        top_result_changed=(
            baseline[0] != candidate[0]
            if baseline and candidate
            else bool(baseline) != bool(candidate)
        ),
        entered_top_k=tuple(key for key in cand_top if key not in base_top_set),
        left_top_k=tuple(key for key in base_top if key not in cand_top_set),
    )


def fuse(
    channels: Sequence[tuple[str, Sequence[ChannelHit]]],
    weights: Mapping[str, float] | None,
    *,
    depth: int | None = None,
) -> list[FusedRow]:
    """Fuse through the REAL :func:`~domain.fusion.rrf`.

    A one-line wrapper that exists to be a single place the harness cannot diverge
    from production. Reimplementing the fusion here — even correctly, even once —
    would mean the harness scored a ranker the service does not run, which is a
    worse outcome than not scoring at all because it is not visibly wrong.
    """
    return rrf(channels, weights=dict(weights) if weights else None, depth=depth)


@dataclass(frozen=True)
class FusedComparison:
    """One query, scored both ways."""

    query: str
    baseline_keys: tuple[object, ...]
    candidate_keys: tuple[object, ...]
    delta: OrderingDelta
    #: ``None`` when unjudged — see the module docstring. Never defaulted to a float.
    baseline_ndcg: float | None = None
    candidate_ndcg: float | None = None
    baseline_rr: float | None = None
    candidate_rr: float | None = None
    #: Free-form provenance: the weight source, the router's modality weights, any
    #: degradations. Carried so a surprising row can be explained without a re-run.
    context: dict[str, Any] = field(default_factory=dict)

    @property
    def ndcg_gain(self) -> float | None:
        """candidate − baseline, or ``None`` if EITHER side is unscoreable.

        Propagating ``None`` rather than treating a missing side as 0.0 is the same
        rule as everywhere else here: a one-sided comparison is not a gain.
        """
        if self.baseline_ndcg is None or self.candidate_ndcg is None:
            return None
        return self.candidate_ndcg - self.baseline_ndcg


def replay_query(
    query: str,
    *,
    channels: Sequence[tuple[str, Sequence[ChannelHit]]],
    fusing_channels: Sequence[SearchChannel],
    profile_weights: Mapping[str, float] | None,
    router_modality_weights: Mapping[str, float] | None,
    reasoning: str | None = None,
    judgments: RelevanceJudgments | None = None,
    k: int = 10,
    depth: int | None = None,
) -> FusedComparison:
    """Score one query both ways through the production pipeline.

    Composes exactly the three steps ``content_search`` takes, in the same order and
    with the same functions:

    1. :func:`~domain.modality_mapping.channel_weights_from_modalities` — four modality
       weights to a weight per FUSING channel.
    2. :func:`~domain.channel_weighting.resolve_channel_weights` — rescale to mean 1.0,
       drop channels the profile does not fuse, and fall back to the profile's static
       weights if the router's answer is unusable.
    3. :func:`~domain.fusion.rrf` — fuse in rank space.

    The baseline runs the same steps with ``router_weights=None``, which is precisely
    what the service does today with ``consult_on_query`` off. That symmetry matters:
    if the baseline were computed by any other route, the comparison would include the
    difference between two code paths as well as the difference between two weightings,
    and there would be no way to tell which produced the delta.

    Args:
        channels: Recorded per-channel ranked lists, in fusion order. Recorded rather
            than live so a scored run is reproducible and needs no AWS.
        fusing_channels: The profile channels that actually retrieved — not the declared
            ones. Weighting a channel that returned nothing attaches a weight to a list
            that was never received.
        router_modality_weights: The router's answer over the four fixed modalities, or
            ``None`` to score the baseline against itself (which must come out inert,
            and is worth running once as a harness self-check).
        judgments: Graded relevance for this query, or ``None``. Absent judgments give
            ``None`` scores, not zero.

    Never raises on a degraded router answer: both resolvers already degrade to the
    profile's weights, and a harness that raised where production degrades would be
    measuring a different system.
    """
    baseline_weighting = resolve_channel_weights(
        channel_ids=[c.channel_id for c in fusing_channels],
        profile_weights=profile_weights,
        router_weights=None,
    )
    baseline_rows = fuse(channels, baseline_weighting.weights, depth=depth)

    mapping = channel_weights_from_modalities(
        router_modality_weights or {}, fusing_channels, reasoning=reasoning
    )
    candidate_weighting = resolve_channel_weights(
        channel_ids=[c.channel_id for c in fusing_channels],
        profile_weights=profile_weights,
        router_weights=mapping.weights if router_modality_weights else None,
    )
    candidate_rows = fuse(channels, candidate_weighting.weights, depth=depth)

    baseline_keys = tuple(row.key for row in baseline_rows)
    candidate_keys = tuple(row.key for row in candidate_rows)

    return FusedComparison(
        query=query,
        baseline_keys=baseline_keys,
        candidate_keys=candidate_keys,
        delta=compare_orderings(baseline_keys, candidate_keys, k=k),
        baseline_ndcg=ndcg_at_k(baseline_keys, judgments, k=k) if judgments else None,
        candidate_ndcg=ndcg_at_k(candidate_keys, judgments, k=k) if judgments else None,
        baseline_rr=reciprocal_rank(baseline_keys, judgments) if judgments else None,
        candidate_rr=reciprocal_rank(candidate_keys, judgments) if judgments else None,
        context={
            # Both sources, so a reader can see the baseline went through the same
            # resolver. A bypassed baseline would have no source to report.
            "baselineWeightSource": baseline_weighting.source,
            "weightSource": candidate_weighting.source,
            "baselineChannelWeights": dict(baseline_weighting.weights),
            "modalityWeights": dict(router_modality_weights or {}),
            "channelWeights": dict(candidate_weighting.weights),
            "reasoning": reasoning,
            "degradations": [
                d.reason for d in (*mapping.degradations, *candidate_weighting.degradations)
            ],
            "skippedReason": candidate_weighting.skipped_reason,
        },
    )


def summarize(comparisons: Sequence[FusedComparison]) -> dict[str, Any]:
    """Aggregate a run into the numbers a decision would rest on.

    Judged and unjudged queries are counted separately and the judged means are taken
    over the judged subset ONLY. An average that silently spanned both would be
    reported over a denominator nobody chose.
    """
    if not comparisons:
        return {"queries": 0, "note": "nothing to summarize"}

    gains = [c.ndcg_gain for c in comparisons if c.ndcg_gain is not None]
    judged = [c for c in comparisons if c.candidate_ndcg is not None]
    inert = [c for c in comparisons if c.delta.is_inert]

    summary: dict[str, Any] = {
        "queries": len(comparisons),
        # Divergence — always available.
        "meanTopKOverlap": sum(c.delta.top_k_overlap for c in comparisons) / len(comparisons),
        "meanDisplacement": sum(c.delta.mean_displacement for c in comparisons) / len(comparisons),
        "topResultChanged": sum(1 for c in comparisons if c.delta.top_result_changed),
        "inertQueries": len(inert),
        # Quality — only where judged.
        "judgedQueries": len(judged),
        "unjudgedQueries": len(comparisons) - len(judged),
    }

    if not gains:
        summary["verdict"] = (
            "NOT SCORED: no query in this run carries relevance judgments, so the "
            "divergence figures above describe how much the ordering MOVED and say "
            "nothing about whether it improved. Do not enable on this evidence."
        )
        return summary

    improved = sum(1 for g in gains if g > 0)
    regressed = sum(1 for g in gains if g < 0)
    summary.update(
        {
            "meanNdcgGain": sum(gains) / len(gains),
            "improved": improved,
            "regressed": regressed,
            "unchanged": len(gains) - improved - regressed,
            "meanBaselineNdcg": sum(c.baseline_ndcg for c in judged if c.baseline_ndcg is not None)
            / len(judged),
            "meanCandidateNdcg": sum(
                c.candidate_ndcg for c in judged if c.candidate_ndcg is not None
            )
            / len(judged),
        }
    )
    if len(judged) < len(comparisons):
        summary["verdict"] = (
            f"PARTIAL: {len(judged)} of {len(comparisons)} queries are judged. The "
            f"nDCG figures cover only those."
        )
    return summary
