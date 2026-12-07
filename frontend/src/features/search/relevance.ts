/**
 * Client-side relevance gating for the results list.
 *
 * WHAT THE SCORES ACTUALLY ARE
 * Measured against a live deployment: `score` is the RRF-fused score, and on one query
 * it ranged 0.00893–0.03217. Two consequences drive everything here.
 *
 * 1. **The scale is not absolute.** RRF sums `1/(k + rank)` across channels, so the
 *    magnitude depends on how many channels ran and how deep the hit was — not on how
 *    good the match is in any transferable sense. A fixed threshold like "0.02" would
 *    mean something different on every query and nothing at all to a user. So the slider
 *    is normalised against the TOP score of the loaded set.
 * 2. **The order is monotonically descending** under a relevance sort. That makes gating
 *    a PREFIX operation, which is what makes this feasible at all — see
 *    {@link shouldFetchMore} for the pagination consequence, which is the non-obvious
 *    part of the whole feature.
 *
 * WHY NORMALISE ON THE TOP SCORE AND NOT THE RANGE
 * Min-max over the loaded set looks more principled and is wrong here: the minimum drops
 * every time a page appends, so the same slider position would mean a different cut-off
 * after each fetch and rows already on screen would disappear underneath the user. The
 * top score is the first item of a descending list, so it is stable for the whole session
 * — the cut-off only moves when the user moves the slider.
 */

/**
 * Default slider position, 0 (show everything) to 1 (top result only).
 *
 * 0.35 keeps the medium-and-up band rather than only the strongest few. On the measured
 * query — top 0.03217, floor 0.00893, so a floor/top ratio of 0.28 — a position of 0.75
 * would have cut 25 rows to about 7, which is not "filter out the weak tail", it is
 * hiding most of the result set. The band between the floor ratio and 1.0 is where the
 * useful travel actually is, so the default sits low inside it.
 */
export const DEFAULT_RELEVANCE = 0.35;

/** Slider position at which gating is off entirely. */
export const RELEVANCE_SHOW_ALL = 0;

/**
 * Whether a relevance threshold may be applied to this result set at all.
 *
 * BOTH facts are required, and the reason each is required is different:
 *
 * - `relevanceOrdered` — under a date sort a score threshold would cut rows out of the
 *   middle of the order the user asked for, rather than off its tail.
 * - `semanticApplied` — a keyword ranking's scores are BM25 magnitudes, not the quantity
 *   the slider's fraction was chosen against, and the slider is not even rendered for one.
 *   Gating on a lingering `rel` in the address therefore filtered rows with no visible
 *   control to undo it.
 *
 * A named predicate rather than an inline `&&` at the call site: this is the composition
 * that was wrong, and the gate, the hidden-count and the paging decision must all read the
 * same answer or the list claims a number it is not showing.
 *
 * Note `semanticApplied` is APPLIED, never merely requested — a semantic search that fell
 * back to keyword has keyword scores.
 */
export function isRelevanceGateActive({
  relevanceOrdered,
  semanticApplied,
}: {
  relevanceOrdered: boolean;
  semanticApplied: boolean;
}): boolean {
  return relevanceOrdered && semanticApplied;
}

/** The minimum a row must score to survive, or `null` when nothing is gated. */
export function relevanceCutoff(
  position: number,
  topScore: number | null | undefined
): number | null {
  if (!(position > RELEVANCE_SHOW_ALL)) return null;
  if (typeof topScore !== 'number' || !Number.isFinite(topScore) || topScore <= 0) return null;
  return topScore * position;
}

/** An item as this module needs to see it — score, or no usable score. */
export interface ScoredItem {
  score?: number | null;
}

/**
 * The top score of a relevance-ordered list.
 *
 * Reads the FIRST scored item rather than taking a max, because the list is already
 * descending and a max would quietly paper over a list that is not — which is exactly the
 * case where gating must not be applied (see {@link gateByRelevance}).
 */
export function topScoreOf(items: readonly ScoredItem[]): number | null {
  for (const item of items) {
    if (typeof item.score === 'number' && Number.isFinite(item.score)) return item.score;
  }
  return null;
}

export interface GateResult<T> {
  /** The rows to render. */
  items: T[];
  /** How many the gate removed, for the "showing N of M" affordance. */
  hidden: number;
  /** Whether gating actually ran. False means the caller must not claim it did. */
  applied: boolean;
}

/**
 * Drop rows that score below the cut-off.
 *
 * Deliberately NOT applied when the list is not descending by score. Under a date sort
 * the scores are in arbitrary order, so a threshold would remove rows from the middle of
 * the user's chosen ordering — they asked for "newest first", and answering with "newest
 * first, except the ones I judged weak, scattered" is a different question. Gating is a
 * relevance affordance and only means anything under a relevance sort.
 *
 * Rows with no score survive regardless: an unscored row is not a low-scoring row, and
 * silently hiding it would make the gate look like it was losing data.
 */
export function gateByRelevance<T extends ScoredItem>(
  items: readonly T[],
  position: number,
  options?: { ordered?: boolean }
): GateResult<T> {
  const ordered = options?.ordered ?? true;
  const cutoff = relevanceCutoff(position, topScoreOf(items));
  if (cutoff === null || !ordered) {
    return { items: [...items], hidden: 0, applied: false };
  }
  const kept = items.filter(
    (item) => typeof item.score !== 'number' || !Number.isFinite(item.score) || item.score >= cutoff
  );
  return { items: kept, hidden: items.length - kept.length, applied: true };
}

/**
 * Whether to pull another page.
 *
 * This is the part that is easy to get backwards, and the reason the monotonicity above
 * matters. Because the list is descending, once a loaded row falls below the cut-off every
 * row on every later page is also below it. Fetching more would spend the most expensive
 * read in the product to retrieve rows that are guaranteed to be filtered straight back
 * out — an invisible infinite scroll that never adds a row.
 *
 * So:
 * - gate off (`position === 0`) → behave normally: keep loading while there is more. This
 *   is the "drag it to low relevance and it shows everything and keeps going" case.
 * - gate on and the tail is still ABOVE the cut-off → the prefix may continue into the
 *   next page, so keep loading.
 * - gate on and the tail has fallen BELOW → the prefix is complete. Stop, even though
 *   `hasNextPage` is true.
 *
 * The virtualizer's own sentinel cannot make this call: it fires on scroll position, and a
 * gated list can be shorter than the viewport, so it would either never fire (stalling a
 * list that should grow) or fire forever against pages that add nothing.
 */
export function shouldFetchMore(
  loaded: readonly ScoredItem[],
  position: number,
  hasNextPage: boolean,
  options?: { ordered?: boolean }
): boolean {
  if (!hasNextPage) return false;
  if (!(position > RELEVANCE_SHOW_ALL)) return true;
  if (options?.ordered === false) return true;
  const cutoff = relevanceCutoff(position, topScoreOf(loaded));
  if (cutoff === null) return true;
  const tail = [...loaded]
    .reverse()
    .find((item) => typeof item.score === 'number' && Number.isFinite(item.score));
  if (!tail || typeof tail.score !== 'number') return true;
  return tail.score >= cutoff;
}
