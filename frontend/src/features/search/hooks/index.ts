/**
 * Search Feature - Custom Hooks
 *
 * Combine the search ADDRESS (the URL — the source of truth for what was searched) with
 * the live infinite query.
 *
 * `useSearchFeature` takes its filters, sort and profile from the route's search params
 * rather than reading them back out of the zustand store. That is deliberate: a store read
 * would leave a window on navigation where the store still held the previous search's
 * facets, so the query would fire once with stale filters before the syncing effect caught
 * up — a flash of the wrong results, and a wasted request. Taking the address directly means
 * the fetch path has one source and no window.
 *
 * The store remains a MIRROR for the three consumers that cannot see this route's search
 * params: the global `SearchInput` in the top bar (the Semantic toggle), chat's
 * `getSelectedProfileId()` (read outside React), and `ResultsHeader`'s query fallback. The
 * mirror is never read by the request path. See `../url-state` for the address contract.
 */

import { useEffect, useMemo, useRef } from 'react';
import { useRecordSearchHistory } from '@/features/me/api/searchStateHooks';
import { useContentSearch, useSearchCapabilities, useSelectableSearchProfiles } from '../api';
import { useSearchPageSize, useSearchActions } from '../store';
import { sortFromUrl, type SearchUrlState } from '../url-state';
import { useSearchTelemetry, type ScopeTelemetry } from './useSearchTelemetry';
import type { ContentSearchItem, SearchFilters } from '../types';

/**
 * Complete search: store-driven filters/sort + live cursor-paginated results from
 * ``POST /search``. Returns the flattened blended items plus facets, per-kind counts,
 * the page-scoped merge report, and the infinite-query controls.
 *
 * ``items`` is HETEROGENEOUS — assets and timeline moments in one ranked list — so a
 * consumer must read each item's ``documentKind`` rather than assume a shape.
 *
 * ``targets`` and ``sortable`` come from CAPABILITIES, not from a result page. Both
 * describe the resolved profile, and deriving them from whatever page 1 contained would
 * make the layout and the sort menu depend on the current query text.
 */
export function useSearchFeature(
  // `types` is not part of the address: the route derives the asset rail's kinds from the
  // resolved scope and passes them alongside the URL state.
  urlState: SearchUrlState & {
    types?: readonly string[];
    entities?: { ids?: readonly string[]; typeIds?: readonly string[] };
  },
  options?: {
    /**
     * Whether to run the ASSET query at all. Off under the `entities` scope: the page shows
     * no assets, so fetching them would spend a request and — worse — leak their counts into
     * a header describing a page they are not on.
     */
    enabled?: boolean;
    /** Scope facts the route resolved, attached to the impression. */
    scopeTelemetry?: ScopeTelemetry;
  }
) {
  const pageSize = useSearchPageSize();
  const actions = useSearchActions();

  // Filters come from the ADDRESS, assembled once. `facetRanges` passes straight through
  // because the address already carries the client's `min`/`max` vocabulary —
  // `buildContentSearchBody` owns the single translation to the query's `gte`/`lte`.
  // `types` is a dependency in its own right: it arrives with capabilities while `f` can
  // keep its identity, and a memo that ignored it would send the asset query unscoped (the
  // same race the old `content.documentKind` pin had, seen live on a test deployment). Keyed by its
  // joined value so a new array of the same kinds does not re-fire the query.
  const typesKey = urlState.types?.join(',') ?? '';
  // The entity selection, keyed by value for the same reason as `types`.
  const entitiesKey = JSON.stringify([
    urlState.entities?.ids ?? [],
    urlState.entities?.typeIds ?? [],
  ]);
  const filters: SearchFilters = useMemo(() => {
    const [ids, typeIds] = JSON.parse(entitiesKey) as [string[], string[]];
    return {
      query: urlState.q ?? '',
      semantic: urlState.semantic,
      facetValues: urlState.f ?? {},
      ...(typesKey ? { types: typesKey.split(',') } : {}),
      ...(ids.length || typeIds.length ? { entities: { ids, typeIds } } : {}),
      facetRanges: urlState.r ?? {},
      facetPresence: urlState.p ?? {},
    };
  }, [urlState.q, urlState.semantic, urlState.f, typesKey, entitiesKey, urlState.r, urlState.p]);
  const sort = useMemo(
    () => sortFromUrl(urlState),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [urlState.sort, urlState.order]
  );

  // The SAME profile choice drives results and capabilities. If they diverged, the
  // sort menu and the layout would describe one profile while the rows came from
  // another — and `undefined` is deliberate for "tenant default", so the server
  // resolves it per query rather than the client pinning an id.
  const selected = urlState.profileId;
  const capabilities = useSearchCapabilities({ profileId: selected });
  const query = useContentSearch(filters, sort, pageSize, {
    profileId: selected,
    // The revision the controls on screen came from, so a republish between the capabilities
    // read and this search is caught instead of executed.
    profileRevision: capabilities.data?.profile?.revision,
    enabled: options?.enabled ?? true,
  });
  const profiles = useSelectableSearchProfiles();

  // Mirror the address into the store for the consumers that cannot see this route's
  // search params: the global top-bar `SearchInput` (its Semantic toggle), chat's
  // `getSelectedProfileId()` (read outside React), and `ResultsHeader`'s query fallback.
  // One-directional and never read back by the request path above, so there is no window
  // in which the store's copy can decide what gets fetched.
  const { setQuery, setFilters, setProfileId } = actions;
  useEffect(() => {
    setQuery(urlState.q ?? '');
    setFilters({ semantic: urlState.semantic });
    setProfileId(urlState.profileId ?? null);
    // The scope is deliberately NOT mirrored. The store's scope is a one-shot choice made OFF
    // the search route for the next search; copying the address into it made one explicit pick
    // stick to every later search, and an address with no scope erase a pending choice.
  }, [urlState.q, urlState.semantic, urlState.profileId, setQuery, setFilters, setProfileId]);

  const results: ContentSearchItem[] = useMemo(
    () => query.data?.pages.flatMap((page) => page.items) ?? [],
    [query.data]
  );
  const pages = query.data?.pages;
  const lastPage = pages && pages.length > 0 ? pages[pages.length - 1] : undefined;
  // Facets and counts are GLOBAL for the search, so the newest page's copy is the
  // current truth; `merge` is page-scoped, and the last page is the one on screen.
  const counts = lastPage?.counts;

  // Rows of a kind the asset rail does not render, which the route drops defensively. Counted
  // so a non-zero number in telemetry says the rail separation leaked.
  const railRowsRemoved = useMemo(
    () =>
      results.filter((item) => item.documentKind !== 'asset' && item.documentKind !== 'segment')
        .length,
    [results]
  );
  const routeScope = options?.scopeTelemetry;
  const scopeTelemetry = useMemo(
    () => (routeScope ? { ...routeScope, railRowsRemoved } : undefined),
    [routeScope, railRowsRemoved]
  );

  const sortable = useMemo(
    () => capabilities.data?.sorts?.map((s) => s.fieldId),
    [capabilities.data]
  );

  // One impression per settled search, and a click recorder joined to it. Emitted from HERE
  // rather than from the route because this is where the flattened result list, the plan and
  // the settle state all already are — and positions must be cumulative across pages.
  const { onResultClick } = useSearchTelemetry({
    query: filters.query ?? '',
    filters,
    sort,
    profileId: urlState.profileId,
    results,
    matchedDocuments: counts?.matchedDocuments,
    searchPlan: lastPage?.searchPlan,
    isLoading: query.isLoading,
    isFetching: query.isFetching,
    hasError: !!query.error,
    scope: scopeTelemetry,
  });

  // ── Record the search in the user's server-side history (plan C.8) ────────
  // Recorded once a search SETTLES, so the entry carries the real result count
  // rather than 0-while-loading. Keyed on query+filters so paging through the
  // same search does not append a duplicate entry per page.
  const recordHistory = useRecordSearchHistory();
  const lastRecorded = useRef<string | null>(null);
  const trimmedQuery = filters.query?.trim() ?? '';
  // There is no blended total to record. `matchedDocuments` is the honest tally of what
  // the search hit; the assets/moments split lives in `counts` for the UI, and flattening
  // it into one history number would invent the very figure the API refuses to send.
  const matchedDocuments = counts?.matchedDocuments ?? 0;
  const profileId = lastPage?.searchPlan?.profile?.profileId;

  useEffect(() => {
    // An empty query is a browse, not a search — recording it would fill the
    // history with blank entries every time the page loads.
    if (!trimmedQuery || query.isLoading || query.isFetching || query.error) return;
    const signature = JSON.stringify({
      q: trimmedQuery,
      values: filters.facetValues ?? {},
      ranges: filters.facetRanges ?? {},
    });
    if (lastRecorded.current === signature) return;
    lastRecorded.current = signature;
    recordHistory.mutate({
      query: trimmedQuery,
      profileId: profileId ?? null,
      resultCount: matchedDocuments,
      filters: { values: filters.facetValues ?? {}, ranges: filters.facetRanges ?? {} },
    });
    // `recordHistory` is a stable mutation object; including it would re-run on
    // every render as react-query swaps its internal state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    trimmedQuery,
    matchedDocuments,
    profileId,
    query.isLoading,
    query.isFetching,
    query.error,
    filters,
  ]);

  return {
    // State
    filters,
    sort,
    results,
    facets: lastPage?.facets,
    /** Global per-kind counts. There is no blended total. */
    counts,
    /** What merging did to the CURRENT page — never a global figure. */
    merge: lastPage?.merge,
    /**
     * The server's account of what it ran. Carries `semantic.requested` vs
     * `semantic.applied`, which is the only evidence that a semantic search came back
     * keyword-only — so a consumer can say so instead of showing plausible results.
     */
    searchPlan: lastPage?.searchPlan,
    /** Sortable allow-list from the profile (undefined → intrinsic sorts only). */
    sortable,
    /**
     * Record a result open, joined to this search's impression.
     *
     * `position` must be the row's index in the FLATTENED list — a page-local index would
     * record a click on the first row of page 3 as position 0.
     */
    onResultClick,
    /** Kinds the profile searches, e.g. ``["assets", "segments"]``. */
    targets: capabilities.data?.targets,
    // Entity FILTER behaviour (`#type` scopes, asset narrowing); scope is `capabilities.scope`.
    entityCapabilities: capabilities.data?.entities,
    capabilitiesLoaded: capabilities.data !== undefined,
    /**
     * The profile's keyword grammar, as advertised.
     *
     * Read by the zero-state to decide whether "match any of these words" is worth offering:
     * under an `and` implicit operator a long query is an AND chain, so one unmatched word
     * empties the page — whereas under `or` the words are already alternatives and the offer
     * would re-run the same search.
     */
    syntax: capabilities.data?.syntax,
    /** Slash-menu commands the resolved profile offers (plan C.4a). */
    inlineCommands: capabilities.data?.inlineCommands,
    /** Profiles the caller may select; `undefined` while loading. */
    profiles: profiles.data,
    /** `null` when following the tenant default. */
    selectedProfileId: urlState.profileId ?? null,
    /**
     * The profile the server RESOLVED for the current selection.
     *
     * Comes from capabilities, not from a result page, so it is known before the
     * first search returns — and `selectedProfileId` is `null` while following the
     * tenant default, which names no profile at all. Anything that must record
     * which lens produced a result (saving a search) has to read this, or it
     * captures `null` whenever the user acts before the query settles.
     */
    resolvedProfileId: capabilities.data?.profile?.profileId,
    // Query status / controls
    isLoading: query.isLoading,
    isFetchingNextPage: query.isFetchingNextPage,
    hasNextPage: query.hasNextPage,
    fetchNextPage: query.fetchNextPage,
    error: query.error,
    // Actions
    ...actions,
  };
}
