/**
 * Emit one impression per settled search, and expose a click recorder joined to it.
 *
 * The client half of search telemetry. Its whole job is to fire exactly once per distinct
 * search and to hand back a `recordClick` that knows which impression it belongs to.
 *
 * ## Once per SEARCH, not once per render or per page
 *
 * The results list is an infinite query, so a naive effect would emit again on every
 * `fetchNextPage`, and React's re-render cadence would emit several times for one search. The
 * guard is a signature over what identifies a search — query, filters, sort, profile — held in a
 * ref, which is the same technique `useSearchFeature` already uses to keep paging from appending
 * duplicate history entries.
 *
 * ## Only once the search has SETTLED
 *
 * An impression recorded mid-fetch would list a partial row set and, worse, would report
 * `matchedDocuments` of 0 for a search that found thousands — poisoning exactly the zero-result
 * metric this stream exists to produce. So it waits for `isLoading`/`isFetching` to clear and
 * skips an errored search entirely: a failed request is not an impression of anything.
 *
 * A zero-result search **is** recorded. It is the single most useful signal here, and the one the
 * old code had no way to see.
 *
 * ## Reformulation
 *
 * Each impression carries a per-tab `searchSessionId`, its `querySequence` in that chain, and the
 * `previousQuery` it followed. The sequence advances only when an impression is actually emitted,
 * so a failed or still-loading search does not leave a gap that would read as a reformulation
 * nobody made.
 */

import { useCallback, useEffect, useMemo, useRef } from 'react';
import {
  newImpressionId,
  recordClick,
  recordImpression,
  searchSessionId,
  type SearchTransitionKind,
} from '../api/telemetry';
import type { ContentSearchItem, SearchFilters, SearchSort } from '../types';

/** Read a row's stable document id, whichever kind it is. */
function docIdOf(item: ContentSearchItem): string | undefined {
  const row = item as { docId?: unknown; doc_id?: unknown; documentKind?: unknown };
  const id = typeof row.docId === 'string' ? row.docId : row.doc_id;
  return typeof id === 'string' && id ? id : undefined;
}

function documentKindOf(item: ContentSearchItem): string | undefined {
  const kind = (item as { documentKind?: unknown }).documentKind;
  return typeof kind === 'string' && kind ? kind : undefined;
}

export interface UseSearchTelemetryArgs {
  query: string;
  filters: SearchFilters;
  sort: SearchSort;
  profileId?: string | null;
  /** The FLATTENED result list — positions are cumulative across pages. */
  results: ContentSearchItem[];
  matchedDocuments?: number;
  searchPlan?: unknown;
  isLoading: boolean;
  isFetching: boolean;
  hasError: boolean;
  /** Scope facts for this search, read at emit time. */
  scope?: ScopeTelemetry;
}

/** What the page searched and how it was reached, attached to the impression. */
export interface ScopeTelemetry {
  scope?: 'assets' | 'entities' | 'all';
  scopeSource?: 'query' | 'url' | 'profile' | 'unavailable';
  transitionOrigin?: SearchTransitionKind;
  railRowsRemoved?: number;
}

export function useSearchTelemetry({
  query,
  filters,
  sort,
  profileId,
  results,
  matchedDocuments,
  searchPlan,
  isLoading,
  isFetching,
  hasError,
  scope,
}: UseSearchTelemetryArgs) {
  /**
   * What makes this a different search from the last one.
   *
   * Deliberately NOT including the result count or the page count: paging deeper into the same
   * search is the same search, and including them would emit an impression per page.
   */
  const signature = useMemo(
    () =>
      JSON.stringify({
        q: query.trim(),
        values: filters.facetValues ?? {},
        ranges: filters.facetRanges ?? {},
        semantic: filters.semantic ?? false,
        sort: sort.field,
        order: sort.order,
        profileId: profileId ?? null,
        // A scope change is a different search of the same words: Assets and All put
        // different things on screen, and the stream must record both.
        scope: scope?.scope ?? null,
      }),
    [query, filters, sort, profileId, scope?.scope]
  );

  const emitted = useRef<string | null>(null);
  const impressionId = useRef<string>(newImpressionId());
  /**
   * Position of this search in its chain, and the query it followed.
   *
   * Counted here rather than server-side because the chain is a client fact: only the tab knows
   * which searches were the same person rephrasing. Both advance **only when an impression is
   * actually emitted**, so a search that failed or was still loading does not consume a sequence
   * number — a gap would read as a reformulation that never happened.
   *
   * `previousQuery` follows the *emitted* query, not the current input, and is deliberately the
   * previous SEARCH rather than the previous keystroke: a reformulation is a re-run, not an edit.
   * It also tracks a filter-only change, where the query text is unchanged and
   * `previousQuery === query` — which is the honest record of "same words, different filters"
   * and is distinguishable from a rephrase by exactly that equality.
   */
  const sequence = useRef(0);
  const previousQuery = useRef<string | undefined>(undefined);

  useEffect(() => {
    // A search that is still running, or that failed, is not an impression of anything.
    if (isLoading || isFetching || hasError) return;
    if (emitted.current === signature) return;
    emitted.current = signature;
    // A new impression id per search, so a click can never be attributed to the previous one.
    impressionId.current = newImpressionId();
    const trimmed = query.trim();

    recordImpression({
      impressionId: impressionId.current,
      query: trimmed || undefined,
      rows: results.flatMap((item, index) => {
        const docId = docIdOf(item);
        // A row with no id cannot be joined to a click, so it is dropped rather than recorded
        // as a position that nothing can ever match.
        if (!docId) return [];
        return [{ docId, position: index, documentKind: documentKindOf(item) }];
      }),
      matchedDocuments,
      searchPlan,
      searchSessionId: searchSessionId(),
      querySequence: sequence.current,
      previousQuery: previousQuery.current,
      ...scope,
    });

    sequence.current += 1;
    previousQuery.current = trimmed || undefined;
    // `results`/`matchedDocuments`/`searchPlan` are read at emit time and must not re-trigger:
    // a new page changes `results` without changing the search, and the signature guard is what
    // decides whether this is a new impression.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, isLoading, isFetching, hasError]);

  /**
   * Record a result open.
   *
   * `position` is the caller's index in the FLATTENED list. Passing a page-local index would
   * record a click on the first row of page 3 as position 0, which silently invalidates every
   * position-based metric with nothing about the data looking wrong.
   */
  const onResultClick = useCallback(
    (docId: string, position: number, documentKind?: string) => {
      if (!docId) return;
      recordClick({
        impressionId: impressionId.current,
        query: query.trim() || undefined,
        docId,
        position,
        documentKind,
        searchPlan,
      });
    },
    [query, searchPlan]
  );

  return { impressionId: impressionId.current, onResultClick };
}
