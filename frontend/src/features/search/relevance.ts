/**
 * Client-side minimum-similarity gating for the results list.
 *
 * WHAT THE SLIDER MEANS
 * The slider is a MINIMUM SIMILARITY, in the units the vector index reports: OpenSearch
 * k-NN on a cosine space returns `(1 + cosine) / 2`, so 0.5 is "unrelated" and 1.0 is
 * "identical". Each semantic hit carries that raw number as `semanticMoment.score`.
 *
 * It used to be a fraction of the TOP fused (RRF) score. That can never reject anything
 * the engine ranked first: RRF only knows rank, so a nonsense query still returned its
 * nearest items at full strength. The raw similarity says whether a hit is close at all.
 *
 * MEASURED (Marengo 3.0 text query -> video clips, nab24): a matching query scores 0.58
 * on the right clip and 0.52-0.54 on the others; nonsense scores 0.49-0.52. The usable
 * band is narrow, which is why the slider spans 0.45-0.70 in steps of 0.01.
 *
 * WHICH ROWS ARE GATED
 * Only rows a vector lane matched (they carry `semanticMoment`). A row with no similarity
 * was found by keyword, and a keyword hit is its own evidence, so it is kept.
 *
 * ORDER IS NOT MONOTONIC. Rows are ordered by fused rank, not by similarity, so a weak row
 * can sit above a strong one. Gating filters row by row, and paging cannot stop early on
 * the first weak row (see {@link shouldFetchMore}).
 */

/** Lowest slider position. At or below it nothing is gated. */
export const SIMILARITY_MIN = 0.45;

/** Highest slider position. */
export const SIMILARITY_MAX = 0.7;

/**
 * Default minimum similarity.
 *
 * Between the matching score (0.58) and the non-matching ones (0.49-0.54) measured on a
 * Marengo 3.0 index, so a nonsense query returns few or no semantic hits. The scale belongs
 * to the embedding model: a different model needs its own default.
 */
export const DEFAULT_RELEVANCE = 0.55;

/** Slider position at which gating is off entirely. */
export const RELEVANCE_SHOW_ALL = SIMILARITY_MIN;

/**
 * Whether a relevance threshold may be applied to this result set at all.
 *
 * BOTH facts are required:
 *
 * - `relevanceOrdered`: under a date sort a threshold would cut rows out of the middle of
 *   the order the user asked for, rather than off its tail.
 * - `semanticApplied`: a keyword ranking has no similarity, and the slider is not rendered
 *   for one. Gating on a lingering `rel` in the address would filter rows with no visible
 *   control to undo it.
 *
 * `semanticApplied` means APPLIED, never merely requested: a semantic search that fell back
 * to keyword has no similarities.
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

/** An item as this module needs to see it: the vector lane's similarity, or none. */
export type ScoredItem = object;

/** The raw similarity of a row, or `null` for a row no vector lane matched. */
export function similarityOf(item: ScoredItem): number | null {
  const moment = (item as { semanticMoment?: { score?: number | null } | null }).semanticMoment;
  const score = moment?.score;
  return typeof score === 'number' && Number.isFinite(score) ? score : null;
}

export interface GateResult<T> {
  /** The rows to render. */
  items: T[];
  /** How many the gate removed, for the hidden-count line. */
  hidden: number;
  /** Whether gating actually ran. False means the caller must not claim it did. */
  applied: boolean;
}

/**
 * Drop rows whose similarity is below `position`.
 *
 * Not applied when the list is not relevance-ordered. Rows with no similarity survive:
 * they were found by keyword, not by a vector lane.
 */
export function gateByRelevance<T extends ScoredItem>(
  items: readonly T[],
  position: number,
  options?: { ordered?: boolean }
): GateResult<T> {
  const ordered = options?.ordered ?? true;
  if (!(position > RELEVANCE_SHOW_ALL) || !ordered) {
    return { items: [...items], hidden: 0, applied: false };
  }
  const kept = items.filter((item) => {
    const similarity = similarityOf(item);
    return similarity === null || similarity >= position;
  });
  return { items: kept, hidden: items.length - kept.length, applied: true };
}

/**
 * Whether to pull another page.
 *
 * Plain `hasNextPage`. The list is ordered by fused rank, not by similarity, so a weak row
 * says nothing about the rows after it, and stopping at the first one would hide strong
 * rows on later pages. The relevance window is bounded server-side, so this is finite.
 */
export function shouldFetchMore(hasNextPage: boolean): boolean {
  return hasNextPage;
}
