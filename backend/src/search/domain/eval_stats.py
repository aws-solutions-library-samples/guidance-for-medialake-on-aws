"""Paired statistics for comparing a fusion variant against what is served.

A mean over a few dozen judged queries says nothing on its own: the judged set is small,
and per-query nDCG is lumpy (a query with one relevant item scores 1.0 or ~0.4). Every
comparison here is PAIRED — the same query under both variants — because the variance
between queries dwarfs the variance a ranking change introduces, and an unpaired test
would drown the second in the first.

Deterministic: the bootstrap takes an explicit seed, so a report is reproducible from the
run file alone.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import mean

__all__ = [
    "PairedComparison",
    "paired_bootstrap_ci",
    "paired_comparison",
    "sign_test_p",
]

#: Differences smaller than this are ties. nDCG is a ratio of float sums, and two orderings
#: that place the same items at the same positions can differ in the last bits.
TIE_EPSILON = 1e-9


def paired_bootstrap_ci(
    deltas: Sequence[float],
    *,
    confidence: float = 0.95,
    resamples: int = 10_000,
    seed: int = 42,
) -> tuple[float, float] | None:
    """Percentile bootstrap interval for the MEAN of paired differences, or ``None`` if empty."""
    if not deltas:
        return None
    rng = random.Random(seed)
    n = len(deltas)
    means = sorted(mean(rng.choices(deltas, k=n)) for _ in range(resamples))
    tail = (1.0 - confidence) / 2.0
    lo = means[int(math.floor(tail * resamples))]
    hi = means[min(resamples - 1, int(math.ceil((1.0 - tail) * resamples)) - 1)]
    return lo, hi


def sign_test_p(wins: int, losses: int) -> float | None:
    """Exact two-sided sign test over non-tied pairs, or ``None`` with no non-tied pairs."""
    n = wins + losses
    if n == 0:
        return None
    k = max(wins, losses)
    tail = sum(math.comb(n, i) for i in range(k, n + 1)) / (2**n)
    return min(1.0, 2.0 * tail)


@dataclass(frozen=True)
class PairedComparison:
    """One variant against the baseline, over the queries both could score."""

    n: int
    mean_delta: float | None
    ci_low: float | None
    ci_high: float | None
    wins: int
    losses: int
    ties: int
    sign_p: float | None
    #: The most negative per-query difference (the worst single loss), or ``None``.
    worst_delta: float | None


def paired_comparison(
    variant: Sequence[float], baseline: Sequence[float], *, seed: int = 42
) -> PairedComparison:
    """Compare paired per-query scores (same order, same length)."""
    if len(variant) != len(baseline):
        raise ValueError("paired scores must be the same length")
    deltas = [v - b for v, b in zip(variant, baseline, strict=True)]
    wins = sum(d > TIE_EPSILON for d in deltas)
    losses = sum(d < -TIE_EPSILON for d in deltas)
    ci = paired_bootstrap_ci(deltas, seed=seed)
    return PairedComparison(
        n=len(deltas),
        mean_delta=mean(deltas) if deltas else None,
        ci_low=ci[0] if ci else None,
        ci_high=ci[1] if ci else None,
        wins=wins,
        losses=losses,
        ties=len(deltas) - wins - losses,
        sign_p=sign_test_p(wins, losses),
        worst_delta=min(deltas) if deltas else None,
    )
