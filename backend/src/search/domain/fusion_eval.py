"""Compare fusion VARIANTS on a judged run, per query class.

The intent-router harness (:mod:`evaluation`) answers one question — does the router move
the ordering, and does a judged run regress — through the production :func:`fusion.rrf`.
This module answers the fusion-weighting question with the same discipline: for every judged
query, score each channel ALONE, plain RRF, the profile's WEIGHTED RRF, and the convex
combination over normalized scores at a sweep of lexical/vector blends, all through the
functions the service runs. Nothing is reimplemented here; a variant's number is the number
production would produce if a profile selected it.

Reported by query CLASS as well as overall, because the plan says so for a reason: a
blend that lifts free-text queries and sinks identifier lookups is not an improvement, it
is a trade, and only the per-class table shows the trade. Every metric is ``None`` when it
cannot be computed (no judgments, or no scores for the convex path) and never a default,
for the reason :mod:`evaluation` gives.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import mean
from typing import Any

from domain.channel_weighting import resolve_channel_weights
from domain.eval_run import ParsedRun
from domain.eval_stats import PairedComparison, paired_comparison
from domain.evaluation import ndcg_at_k, reciprocal_rank
from domain.fusion import ChannelHit, convex_combination, rrf
from domain.modality_mapping import channel_weights_from_modalities
from domain.profile import ChannelKind

#: The variant every other one is compared against: what the deployment actually ranked.
BASELINE = "served"

#: The lexical/vector blends swept for the convex variant. ``alpha`` is the LEXICAL share;
#: vector channels share ``1 - alpha`` equally. 0.5 is the unweighted blend.
DEFAULT_ALPHAS: tuple[float, ...] = (0.3, 0.5, 0.7)

UNCLASSIFIED = "unclassified"


@dataclass(frozen=True)
class VariantScore:
    variant: str
    ndcg: float | None
    mrr: float | None
    #: Why a metric is None, when it is: ``unjudged`` or ``noScores``.
    reason: str | None = None


@dataclass(frozen=True)
class QueryVariants:
    query: str
    query_class: str
    scores: tuple[VariantScore, ...]


def _convex_weights(fusing: Sequence[Any], alpha: float) -> dict[str, float]:
    lexical = [c.channel_id for c in fusing if c.kind is ChannelKind.LEXICAL]
    vector = [c.channel_id for c in fusing if c.kind is not ChannelKind.LEXICAL]
    weights: dict[str, float] = {}
    for cid in lexical:
        weights[cid] = alpha / len(lexical)
    for cid in vector:
        weights[cid] = (1.0 - alpha) / len(vector)
    return weights


def served_weights(q: Any) -> dict[str, float] | None:
    """The weights the deployment USED for this query.

    RECORDED when the run carries ``servedWeights`` (``fusion.channelWeights`` from the
    plan) — the only trustworthy source. Reconstructed through the production resolver
    only for a run recorded before that field existed, and then a parity check
    (:func:`parity`) is what says whether the reconstruction can be trusted: the harness's
    reconstruction was wrong once, because the capture dropped channel modalities.
    """
    if q.served_weights:
        return dict(q.served_weights)
    router = None
    if q.router_modality_weights:
        mapping = channel_weights_from_modalities(
            q.router_modality_weights, list(q.fusing_channels), reasoning=q.router_reasoning
        )
        router = mapping.weights or None
    return resolve_channel_weights(
        channel_ids=[c.channel_id for c in q.fusing_channels],
        profile_weights=q.profile_weights,
        router_weights=router,
        multiply_prior=q.routing_mode == "multiply",
    ).weights


def _rrf_keys(q: Any, weights: Mapping[str, float] | None, depth: int | None) -> list[object]:
    kwargs: dict[str, Any] = {"weights": weights, "depth": q.fusion_depth or depth}
    if q.rrf_k:
        kwargs["rrf_k"] = q.rrf_k
    return [row.key for row in rrf(q.channels, **kwargs)]


@dataclass(frozen=True)
class Parity:
    """Whether replaying a query's recorded inputs reproduces what was served."""

    query: str
    #: ``True``/``False`` when ``servedKeys`` were recorded; ``None`` when they were not.
    matches: bool | None
    #: First differing position (1-based), when they differ.
    first_difference: int | None = None


def parity(run: ParsedRun, *, prefix: int | None = None) -> list[Parity]:
    """Replay ``served`` for every query and compare it with the recorded served order.

    Compared over the recorded prefix (or ``prefix`` keys). A query that does not match is
    a query the harness would score against a ranking the deployment never produced, so
    :func:`score_variants` scores it as ``parityFailed`` instead.
    """
    out: list[Parity] = []
    for q in run.queries:
        if not q.served_keys:
            out.append(Parity(q.query, None))
            continue
        expected = list(q.served_keys)[: prefix or len(q.served_keys)]
        replayed = [str(k) for k in _rrf_keys(q, served_weights(q), run.depth)][: len(expected)]
        if replayed == expected:
            out.append(Parity(q.query, True))
            continue
        diff = next(
            (i + 1 for i, (a, b) in enumerate(zip(replayed, expected, strict=False)) if a != b),
            min(len(replayed), len(expected)) + 1,
        )
        out.append(Parity(q.query, False, diff))
    return out


def coverage(run: ParsedRun) -> list[dict[str, Any]]:
    """Per query: judged-relevant items no channel retrieved at all.

    Such an item scores zero under EVERY fusion variant, so it bounds what fusion tuning
    can achieve; it is a retrieval gap, reported rather than excluded (excluding it would
    flatter every variant equally and hide the gap).
    """
    rows: list[dict[str, Any]] = []
    for q in run.queries:
        relevant = {k for k, v in (q.judgments or {}).items() if v > 0}
        if not relevant:
            continue
        scope = getattr(q, "judgment_scope", "exact")
        retrieved = {
            fold_to_asset(h.key) if scope == "asset" else h.key
            for _, hits in q.channels
            for h in hits
        }
        missing = sorted(str(k) for k in relevant - retrieved)
        rows.append(
            {
                "query": q.query,
                "queryClass": q.query_class or UNCLASSIFIED,
                "relevant": len(relevant),
                "missingFromAllChannels": missing,
            }
        )
    return rows


def _has_scores(channels: Sequence[tuple[str, Sequence[ChannelHit]]]) -> bool:
    return all(h.score is not None for _, hits in channels for h in hits) and any(
        hits for _, hits in channels
    )


def score_variants(
    run: ParsedRun,
    *,
    alphas: Sequence[float] = DEFAULT_ALPHAS,
) -> list[QueryVariants]:
    """Score every query of ``run`` under every variant.

    Variants, in report order:

    * ``channel:<id>`` — that channel's own ranking, as retrieved.
    * ``rrf`` — plain reciprocal-rank fusion, no weights.
    * ``rrf:profile`` — RRF with the profile's static weights alone.
    * ``served`` — what the deployment ranked: the router's per-query weights when the
      query was routed, else the profile's. THE baseline every win/loss is against.
    * ``router×a=<alpha>`` — the router's weights multiplied by the static prior at lexical
      share ``alpha`` (routed runs only).
    * ``rrf:a=<alpha>`` — RRF with lexical share ``alpha`` spread over the lexical channels
      and ``1 - alpha`` over the vector ones: what ``fusion.channelWeights`` can express now.
    * ``convex:a=<alpha>`` — convex combination over normalized scores at the same shares;
      ``None`` with reason ``noScores`` when the capture carries no scores.
    """
    out: list[QueryVariants] = []
    parity_by_query = {p.query: p for p in parity(run)}
    for q in run.queries:
        scores: list[VariantScore] = []
        if parity_by_query[q.query].matches is False:
            # The replay does not reproduce what was served: every number for this query
            # would be measured against a ranking nobody saw. Recorded, not scored.
            out.append(
                QueryVariants(
                    q.query,
                    q.query_class or UNCLASSIFIED,
                    (VariantScore(BASELINE, None, None, "parityFailed"),),
                )
            )
            continue
        for channel_id, hits in q.channels:
            scores.append(_score(f"channel:{channel_id}", [h.key for h in hits], q, run.k))
        scores.append(_score("rrf", _rrf_keys(q, None, run.depth), q, run.k))
        scores.append(_score("rrf:profile", _rrf_keys(q, q.profile_weights, run.depth), q, run.k))
        served = served_weights(q)
        scores.append(_score(BASELINE, _rrf_keys(q, served, run.depth), q, run.k))
        # Weighted RRF at the same lexical shares: the change a profile can make TODAY
        # (`fusion.channelWeights`) without switching strategy. If it captures the lift,
        # it is the smaller controlled change.
        for alpha in alphas:
            weights = _convex_weights(q.fusing_channels, alpha)
            scores.append(_score(f"rrf:a={alpha:g}", _rrf_keys(q, weights, run.depth), q, run.k))
        # The router's answer over a static prior: keeps the per-query signal, bounds the
        # share the vector lanes can take. Only meaningful on a routed run.
        if q.router_modality_weights:
            for alpha in alphas:
                prior = _convex_weights(q.fusing_channels, alpha)
                combined = {cid: w * prior.get(cid, 1.0) for cid, w in (served or {}).items()}
                scores.append(
                    _score(f"router×a={alpha:g}", _rrf_keys(q, combined, run.depth), q, run.k)
                )
        has_scores = _has_scores(q.channels)
        for alpha in alphas:
            name = f"convex:a={alpha:g}"
            if not has_scores:
                scores.append(VariantScore(name, None, None, "noScores"))
                continue
            rows = convex_combination(
                q.channels, weights=_convex_weights(q.fusing_channels, alpha), depth=run.depth
            )
            scores.append(_score(name, [row.key for row in rows], q, run.k))
        out.append(QueryVariants(q.query, q.query_class or UNCLASSIFIED, tuple(scores)))
    return out


def fold_to_asset(key: object) -> object:
    """``segment|a1|0|5000`` / ``asset|a1`` → ``a1``; anything else unchanged.

    For ``judgmentScope: asset``. Folding happens on the RANKED keys, and duplicates of one
    asset are then collapsed to their first position, so a page that shows five moments of
    the relevant programme is credited once, at the rank the first one held — the same way
    a reader would count it.
    """
    if isinstance(key, str) and "|" in key:
        parts = key.split("|")
        if len(parts) >= 2:
            return parts[1]
    return key


def _ranked_for_scope(ranked: Sequence[object], scope: str) -> list[object]:
    if scope != "asset":
        return list(ranked)
    seen: set[object] = set()
    out: list[object] = []
    for key in ranked:
        folded = fold_to_asset(key)
        if folded in seen:
            continue
        seen.add(folded)
        out.append(folded)
    return out


def _score(name: str, ranked: Sequence[object], q: Any, k: int) -> VariantScore:
    if not q.judgments:
        return VariantScore(name, None, None, "unjudged")
    scoped = _ranked_for_scope(ranked, getattr(q, "judgment_scope", "exact"))
    return VariantScore(
        name, ndcg_at_k(scoped, q.judgments, k=k), reciprocal_rank(scoped, q.judgments), None
    )


@dataclass(frozen=True)
class VariantSummary:
    variant: str
    #: Queries where BOTH this variant and the default were computable — the paired set the
    #: means are taken over. A variant that cannot score some queries (no scores) is compared
    #: on the queries it can, and ``unmeasured`` says how many it could not.
    judged: int
    mean_ndcg: float | None
    mean_mrr: float | None
    #: Wins/losses on nDCG against ``served`` (what the deployment ranked), paired queries only.
    wins_vs_default: int = 0
    losses_vs_default: int = 0
    #: The default's mean over the SAME paired queries, so the two numbers are comparable.
    default_mean_ndcg: float | None = None
    #: Judged queries this variant could not score (``noScores``).
    unmeasured: int = 0


def _mean(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return mean(present) if present else None


def summarize_variants(
    results: Sequence[QueryVariants],
) -> dict[str, list[VariantSummary]]:
    """Per-class and overall summaries, keyed by class (``"*"`` is overall).

    A variant beats the default on a query when its nDCG is strictly higher; ties count
    for neither side. Means are over queries where the metric was computable, and the
    ``judged`` count says how many that was, so a mean over two queries cannot pass for a
    finding.
    """
    by_class: dict[str, list[QueryVariants]] = {"*": list(results)}
    for r in results:
        by_class.setdefault(r.query_class, []).append(r)

    out: dict[str, list[VariantSummary]] = {}
    for cls, rows in by_class.items():
        # The row with the most variants defines the order: a parity-failed query carries
        # only the baseline, and must not hide every other variant from its class.
        widest = max(rows, key=lambda r: len(r.scores)) if rows else None
        variants = [v.variant for v in widest.scores] if widest else []
        summaries: list[VariantSummary] = []
        for variant in variants:
            ndcgs: list[float] = []
            mrrs: list[float] = []
            base_ndcgs: list[float] = []
            wins = losses = unmeasured = 0
            for r in rows:
                mine = next((v for v in r.scores if v.variant == variant), None)
                base = next((v for v in r.scores if v.variant == BASELINE), None)
                if base is None or base.ndcg is None:
                    continue  # unjudged query: nobody is measured on it
                if mine is None or mine.ndcg is None:
                    unmeasured += 1
                    continue
                ndcgs.append(mine.ndcg)
                mrrs.append(mine.mrr if mine.mrr is not None else 0.0)
                base_ndcgs.append(base.ndcg)
                if mine.ndcg > base.ndcg + 1e-9:
                    wins += 1
                elif mine.ndcg < base.ndcg - 1e-9:
                    losses += 1
            summaries.append(
                VariantSummary(
                    variant=variant,
                    judged=len(ndcgs),
                    mean_ndcg=_mean(ndcgs),
                    mean_mrr=_mean(mrrs),
                    wins_vs_default=wins,
                    losses_vs_default=losses,
                    default_mean_ndcg=_mean(base_ndcgs),
                    unmeasured=unmeasured,
                )
            )
        out[cls] = summaries
    return out


#: Fusion evaluation gate thresholds.
NON_INFERIORITY_MARGIN = -0.02
MAX_QUERY_LOSS = -0.15
#: Classes where a single query losing blocks the change outright.
NO_LOSS_CLASSES: frozenset[str] = frozenset({"identifier"})


@dataclass(frozen=True)
class GateVerdict:
    variant: str
    passed: bool
    reasons: tuple[str, ...]
    overall: PairedComparison | None


def _paired_scores(
    results: Sequence[QueryVariants], variant: str, query_class: str | None = None
) -> tuple[list[float], list[float], int]:
    mine: list[float] = []
    base: list[float] = []
    unmeasured = 0
    for r in results:
        if query_class is not None and r.query_class != query_class:
            continue
        b = next((v for v in r.scores if v.variant == BASELINE), None)
        if b is None or b.ndcg is None:
            continue
        m = next((v for v in r.scores if v.variant == variant), None)
        if m is None or m.ndcg is None:
            unmeasured += 1
            continue
        mine.append(m.ndcg)
        base.append(b.ndcg)
    return mine, base, unmeasured


def gate(results: Sequence[QueryVariants], variant: str, *, min_judged: int = 10) -> GateVerdict:
    """Apply the Gate 4 rules to one variant. Every failed rule is named.

    1. at least ``min_judged`` paired queries, and none the variant could not score;
    2. the paired bootstrap 95% CI of the mean nDCG difference lies above 0;
    3. every class is non-inferior: its mean difference ≥ ``NON_INFERIORITY_MARGIN``;
    4. no query in :data:`NO_LOSS_CLASSES` loses at all;
    5. no query loses more than ``MAX_QUERY_LOSS``.

    Parity failures are already excluded upstream (their baseline is unscored).
    """
    reasons: list[str] = []
    mine, base, unmeasured = _paired_scores(results, variant)
    if len(mine) < min_judged:
        reasons.append(f"only {len(mine)} paired judged queries (need {min_judged})")
    if unmeasured:
        reasons.append(f"{unmeasured} judged queries could not be scored by this variant")
    overall = paired_comparison(mine, base) if mine else None
    if overall is not None:
        if overall.ci_low is None or overall.ci_low <= 0:
            reasons.append(
                f"95% CI of the mean nDCG difference [{overall.ci_low:.4f}, "
                f"{overall.ci_high:.4f}] does not lie above 0"
            )
        if overall.worst_delta is not None and overall.worst_delta < MAX_QUERY_LOSS:
            reasons.append(
                f"a query loses {overall.worst_delta:.4f}, beyond the {MAX_QUERY_LOSS} bound"
            )
    for cls in sorted({r.query_class for r in results}):
        cm, cb, _ = _paired_scores(results, variant, cls)
        if not cm:
            continue
        c = paired_comparison(cm, cb)
        if c.mean_delta is not None and c.mean_delta < NON_INFERIORITY_MARGIN:
            reasons.append(
                f"class {cls!r} is inferior (mean delta {c.mean_delta:.4f} < "
                f"{NON_INFERIORITY_MARGIN})"
            )
        if cls in NO_LOSS_CLASSES and c.losses:
            reasons.append(f"{c.losses} {cls!r} queries lose")
    return GateVerdict(variant, not reasons, tuple(reasons), overall)


def recommendation(results: Sequence[QueryVariants], *, min_judged: int = 10) -> str:
    """One sentence the gate can act on, or the reasons nothing qualifies.

    Channel-alone variants are diagnostics and never candidates. Among the variants that
    pass :func:`gate`, the one with the highest mean difference is named.
    """
    candidates = sorted(
        {
            v.variant
            for r in results
            for v in r.scores
            if v.variant != BASELINE and not v.variant.startswith("channel:")
        }
    )
    verdicts = [gate(results, v, min_judged=min_judged) for v in candidates]
    passing = [v for v in verdicts if v.passed and v.overall is not None]
    if not passing:
        judged = len(_paired_scores(results, BASELINE)[0])
        return f"No variant passes Gate 4 over {judged} judged queries: no change justified."
    best = max(passing, key=lambda v: v.overall.mean_delta or 0.0)
    o = best.overall
    return (
        f"{best.variant} passes Gate 4: mean nDCG delta {o.mean_delta:+.4f} "
        f"(95% CI [{o.ci_low:+.4f}, {o.ci_high:+.4f}]), {o.wins} wins / {o.losses} losses, "
        f"sign test p={o.sign_p:.4f}, worst query {o.worst_delta:+.4f}; a candidate for one "
        "controlled change."
    )
