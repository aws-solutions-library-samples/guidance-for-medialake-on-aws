/**
 * What to offer when a search returns nothing.
 *
 * Aggregated UX guidance puts abandonment after a zero-result page at roughly 69%, and the
 * page said one thing: "No results found". On the asset-only path it said nothing at all —
 * `AssetShowcase`'s empty state is a browse-empty ("no assets yet"), which is a different
 * claim.
 *
 * Everything here is derived from data the response already carries, so this is presentation
 * rather than retrieval: the active filters, the plan's typed degradations, and the profile's
 * own syntax policy. Pure and React-free so the ordering rules are testable without rendering.
 *
 * ## Recovery options are ordered by likelihood of being the cause
 *
 * 1. **Filters.** Far and away the most common reason a query that clearly should match does
 *    not, and the only one the user can undo in one click.
 * 2. **Degradations.** The server may already have said why — a facet it could not bind, a
 *    channel that did not run. That is a better answer than any guess.
 * 3. **A narrow query.** With the profile's implicit operator at `and`, a long query is an AND
 *    chain, so one unmatched word empties the page.
 * 4. **A way out.** Recent searches, offered last because it abandons the current attempt.
 *
 * ## Two things deliberately NOT offered
 *
 * - **"N moments match — show moments".** Per-kind counts are computed over the same filtered
 *   query, so when a kind facet is the cause the counts are zero too and cannot reveal the
 *   hidden matches. Removing that facet's chip is the real action, and option 1 already is it.
 * - **A spelling correction.** Fuzziness was removed from the query path deliberately
 *   (`combined_fields` does not support it), so there is nothing to derive a "did you mean"
 *   from yet. Guessing one client-side would be an invented answer.
 */

/** One offered action, in render order. */
export type ZeroStateAction =
  /** Drop every facet selection and range. */
  | { kind: 'clearFilters'; filterCount: number }
  /** Re-run the query with the words OR-ed instead of AND-ed. */
  | { kind: 'relaxToAny'; query: string }
  /** Give up on this query and pick a previous one. */
  | { kind: 'recentSearches' };

export interface ZeroStateModel {
  /** Why the page is empty, as far as the response can tell. */
  cause: 'filters' | 'degraded' | 'narrowQuery' | 'noMatch' | 'emptyLibrary';
  actions: ZeroStateAction[];
  /** User-visible degradations, already filtered — the server's own explanation. */
  explanations: string[];
}

/** The minimum of a degradation this module reads. */
interface DegradationLike {
  kind?: unknown;
  reason?: unknown;
  fieldId?: unknown;
  feature?: unknown;
  userVisible?: unknown;
  detail?: unknown;
}

/**
 * Split a query into terms, keeping a quoted phrase whole.
 *
 * Quote-aware because relaxing `"live concert" sunset` must produce
 * `"live concert", sunset` and not three fragments — the phrase is one term the user asked
 * to match exactly, and breaking it changes what they asked for rather than widening it.
 */
export function splitQueryTerms(query: string): string[] {
  const terms: string[] = [];
  let current = '';
  let inQuotes = false;
  for (const ch of query) {
    if (ch === '"') {
      inQuotes = !inQuotes;
      current += ch;
      continue;
    }
    if (!inQuotes && /\s/.test(ch)) {
      if (current) terms.push(current);
      current = '';
      continue;
    }
    current += ch;
  }
  if (current) terms.push(current);
  return terms;
}

/**
 * The query rewritten so any one term can match, or `null` when that changes nothing.
 *
 * Uses the **comma** operator rather than a `minimum_should_match` request parameter, because
 * comma is already the user-facing OR in this grammar ("comma binds loosest → alternatives")
 * and `minimum_should_match` is a profile setting with no request-level equivalent. So the
 * relaxed query is one the user could have typed themselves — which is what makes it honest to
 * put in the search box and to record in history.
 *
 * Returns `null` when there is nothing to relax: fewer than two terms, or the query already
 * carries a comma and therefore already has alternatives.
 */
export function relaxToAny(query: string): string | null {
  const trimmed = query.trim();
  if (!trimmed || trimmed.includes(',')) return null;
  const terms = splitQueryTerms(trimmed);
  if (terms.length < 2) return null;
  return terms.join(', ');
}

/** Degradations the server marked as worth showing a user. */
export function userVisibleExplanations(degradations: readonly DegradationLike[] = []): string[] {
  const texts = degradations
    .filter((d) => d.userVisible === true)
    .map((d) => {
      // `detail` is the server's own sentence when it wrote one; otherwise the reason is the
      // most specific thing it said. Never the raw `kind`, which is an enum name.
      const detail = typeof d.detail === 'string' && d.detail ? d.detail : null;
      const reason = typeof d.reason === 'string' && d.reason ? d.reason : null;
      return detail ?? reason;
    })
    .filter((text): text is string => text !== null);
  // Every channel a skip applies to reports it, often in the same sentence; the reader needs
  // it once, and the rendered list keys its rows by the text.
  return [...new Set(texts)];
}

export interface BuildZeroStateArgs {
  query: string;
  facetValues: Record<string, string[]>;
  facetRanges: Record<string, { min?: string; max?: string }>;
  /** `searchPlan.degradations`, as returned. */
  degradations?: readonly DegradationLike[];
  /** `capabilities.syntax.implicitOperator` — `'and'` is what makes a long query narrow. */
  implicitOperator?: string;
  /** Whether the user has any search history to fall back to. */
  hasHistory?: boolean;
}

/**
 * Decide what an empty result set should say and offer.
 *
 * The `emptyLibrary` cause is separated out on purpose: an empty query with no filters returns
 * everything newest-first, so zero rows means there is nothing to find — which is a setup
 * state, not a failed search, and offering to "clear filters" or "match any word" there would
 * be nonsense.
 */
export function buildZeroState({
  query,
  facetValues,
  facetRanges,
  degradations = [],
  implicitOperator,
  hasHistory = false,
}: BuildZeroStateArgs): ZeroStateModel {
  const filterCount =
    Object.values(facetValues).filter((v) => v.length > 0).length + Object.keys(facetRanges).length;
  const explanations = userVisibleExplanations(degradations);
  const trimmed = query.trim();

  if (!trimmed && filterCount === 0) {
    return { cause: 'emptyLibrary', actions: [], explanations };
  }

  const actions: ZeroStateAction[] = [];
  if (filterCount > 0) actions.push({ kind: 'clearFilters', filterCount });

  // Only worth offering where the implicit operator actually is AND. Under OR the words are
  // already alternatives, so the "try any of these" button would re-run the same search.
  const relaxed = implicitOperator === 'and' ? relaxToAny(trimmed) : null;
  if (relaxed) actions.push({ kind: 'relaxToAny', query: relaxed });

  if (hasHistory) actions.push({ kind: 'recentSearches' });

  const cause: ZeroStateModel['cause'] =
    filterCount > 0
      ? 'filters'
      : explanations.length > 0
        ? 'degraded'
        : relaxed
          ? 'narrowQuery'
          : 'noMatch';

  return { cause, actions, explanations };
}
