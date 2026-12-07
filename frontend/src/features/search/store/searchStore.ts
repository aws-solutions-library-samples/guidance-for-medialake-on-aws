/**
 * Search Feature - Zustand Store
 *
 * Holds only what the ADDRESS does not: the `pageSize` preference, the transient
 * `focusedFacetFieldId`, and a mirror of the address (`filters.query`,
 * `filters.semantic`, `profileId`) for the three consumers that cannot see the search
 * route's params — the global top-bar `SearchInput`, chat's `getSelectedProfileId()`, and
 * `ResultsHeader`'s query fallback.
 *
 * **Facet selections, sort and profile live in the URL**, not here: see
 * `../url-state`. `filters.facetValues` / `filters.facetRanges` remain on the type because
 * `buildContentSearchBody` consumes that shape, but nothing writes them into this store —
 * `useSearchFeature` assembles them from the address. Cursor pagination is managed by the
 * infinite query in `../api`. Follows the atomic-selector + actions-namespace pattern
 * (never exports the store directly).
 */

import { create } from 'zustand';
import { subscribeWithSelector, persist } from 'zustand/middleware';
import type { SearchActions, SearchFilters, SearchState } from '../types';
import { DEFAULT_PAGE_SIZE } from '../constants';

const DEFAULT_FILTERS: SearchFilters = {
  query: '',
  facetValues: {},
  facetRanges: {},
};

interface SearchStore extends SearchState {
  actions: SearchActions;
}

/**
 * Internal store - not exported directly.
 */
const useSearchStoreInternal = create<SearchStore>()(
  subscribeWithSelector(
    persist(
      (set) => ({
        // State
        filters: DEFAULT_FILTERS,
        pageSize: DEFAULT_PAGE_SIZE,
        // `null` = use the tenant default, resolved server-side per query. Not the
        // default profile's id: pinning that would freeze the user on whichever
        // profile was default when they last searched.
        profileId: null,
        scope: null,
        focusedFacetFieldId: null,
        filtersModalOpen: false,

        // Actions namespace
        actions: {
          setQuery: (query: string) => set((state) => ({ filters: { ...state.filters, query } })),

          setFilters: (filters: Partial<SearchFilters>) =>
            set((state) => ({ filters: { ...state.filters, ...filters } })),

          setPageSize: (pageSize: number) => set({ pageSize }),

          setProfileId: (profileId: string | null) => set({ profileId }),

          setScope: (scope) => set({ scope }),

          setFocusedFacetField: (focusedFacetFieldId: string | null) =>
            set({ focusedFacetFieldId }),

          setFiltersModalOpen: (filtersModalOpen: boolean) => set({ filtersModalOpen }),
        },
      }),
      {
        name: 'search-store',
        // A client-only `recentSearches` array used to be persisted here. It was
        // deleted, not migrated: no component ever read it, and server-owned history
        // (`GET me/search/history`) replaced it. An existing browser may still hold the
        // key under `search-store`; zustand's shallow merge would spread it back onto
        // state as an unread extra property, which is inert — a migration to strip it
        // would be more code than the value it removes.
        // `pageSize` USED to be persisted and no longer is. It is a code constant
        // (`DEFAULT_PAGE_SIZE`), not a preference: `setPageSize` is exported but wired
        // to no UI, so a stored number could only ever be a past default. Persisting it
        // meant raising the constant changed nothing for anyone who had already
        // searched — the fix would look right in a fresh incognito window and be
        // invisible for every real user. See `merge` for why removing it from here is
        // not sufficient on its own.
        partialize: (state) => ({
          // Persisted: a chosen profile should survive a reload.
          profileId: state.profileId,
          // `scope` is NOT persisted. It is a one-shot choice for the next search made off the
          // search route; persisting it is what made one pick of Entities apply to every search
          // afterwards, across reloads, with nothing on screen saying why.
        }),
        /*
          Drop any legacy persisted `pageSize` on the way in.

          Removing it from `partialize` only stops FUTURE writes. Existing browsers
          still hold the old key, and zustand's default merge spreads the stored object
          over the initial state, so a stale 24 would keep winning until some unrelated
          state change happened to rewrite storage.

          `migrate` cannot do this job, which cost a debugging round to learn. zustand 5
          only calls it when the stored blob carries a NUMERIC version:

              typeof deserializedStorageValue.version === "number" && ... !== options.version

          and a blob written before this store had a version at all has no `version`
          field, so `migrate` never fires for precisely the browsers that need it.
          `merge` always runs, which is why the correction lives here.
        */
        merge: (persisted, current) => {
          // `scope` is dropped for the same reason as `pageSize`: an older blob still carries
          // it, and spreading it back in would restore the sticky scope this store stopped
          // persisting.
          // eslint-disable-next-line @typescript-eslint/no-unused-vars
          const { pageSize, scope, ...rest } = (persisted ?? {}) as Partial<SearchState>;
          return { ...current, ...rest };
        },
      }
    )
  )
);

// PUBLIC API - Atomic Selectors

/** Get the current search query string. */
export const useSearchQuery = () => useSearchStoreInternal((s) => s.filters.query);

/** Get the current search filters. */
export const useSearchFilters = () => useSearchStoreInternal((s) => s.filters);

/** Get the current page size. */
export const useSearchPageSize = () => useSearchStoreInternal((s) => s.pageSize);

/**
 * The chosen profile, read OUTSIDE React.
 *
 * For callers that are plain functions rather than components — the chat context
 * builder derives its payload from the pathname in a helper, not a hook. Reading the
 * store directly is honest; parsing the persisted localStorage blob would duplicate
 * zustand's serialisation format and drift from it silently.
 */
export const getSelectedProfileId = (): string | null =>
  useSearchStoreInternal.getState().profileId;

/**
 * The chosen profile, for components.
 *
 * The store rather than the router, because the global search bar renders above the route
 * tree and outside it in tests and stories; `useSearch` would make a shared control require
 * a router match to exist at all. The route already mirrors the URL into this store, so this
 * is the same value one dependency earlier.
 */
export const useSelectedProfileId = (): string | null => useSearchStoreInternal((s) => s.profileId);

/** The scope chosen off the search route, or `null` to follow the profile. */
export const useSelectedScope = () => useSearchStoreInternal((s) => s.scope);

/** The facet field the slash menu asked to reveal, or `null`. */
export const useFocusedFacetField = () => useSearchStoreInternal((s) => s.focusedFacetFieldId);

/** Whether the filters modal is open. */
export const useFiltersModalOpen = () => useSearchStoreInternal((s) => s.filtersModalOpen);

/** Get all search actions. */
export const useSearchActions = () => useSearchStoreInternal((s) => s.actions);
