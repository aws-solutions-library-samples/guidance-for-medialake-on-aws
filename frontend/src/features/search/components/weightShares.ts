/**
 * Turning retrieval weights into something that can be drawn.
 *
 * Its own module rather than a second export from `SearchRationale`: mixing a helper in
 * with a component defeats fast refresh, and this is pure logic with its own tests.
 */

/** A lane's share of the total weight, ready to render. */
export interface WeightSlice {
  key: string;
  label: string;
  /** Fraction of the total, 0..1 — NOT the raw weight, which need not sum to 1. */
  share: number;
}

/**
 * Normalise raw weights into shares that sum to 1.
 *
 * **The raw weights cannot be rendered as percentages.** The router's modality weights
 * happen to sum to 1, but the derived per-channel weights emphatically do not — the live
 * response carries `video-visual: 1.667`, which printed directly would read "167%".
 * Dividing by the observed total is the only reading that holds for both shapes, and a
 * share is also the honest quantity: what matters is a lane's weight RELATIVE to the
 * others, not its absolute number.
 *
 * Non-finite and non-positive weights are DROPPED rather than clamped. A negative or `NaN`
 * weight is a server bug, and clamping it to zero would draw it as a legitimate "this lane
 * did not matter" — hiding the bug behind a plausible-looking bar.
 *
 * Returns `[]` rather than dividing by zero when nothing is usable.
 */
export function toWeightShares(
  weights: Record<string, number> | undefined,
  labelFor: (key: string) => string
): WeightSlice[] {
  const usable = Object.entries(weights ?? {}).filter(
    ([, weight]) => typeof weight === 'number' && Number.isFinite(weight) && weight > 0
  );
  const total = usable.reduce((sum, [, weight]) => sum + weight, 0);
  if (total <= 0) return [];

  return usable
    .map(([key, weight]) => ({ key, label: labelFor(key), share: weight / total }))
    .sort((left, right) => right.share - left.share);
}

/** `0.4` → `40%`, at whole-number precision because a weight is not a measurement. */
export function asPercent(share: number): string {
  return `${Math.round(share * 100)}%`;
}
