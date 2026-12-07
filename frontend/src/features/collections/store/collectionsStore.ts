/**
 * Collections Feature - Zustand Store
 *
 * Follows the atomic selector pattern with actions namespace.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import type {
  CollectionsState,
  CollectionsActions,
  CollectionFilters,
  CollectionSort,
} from '../types';

const DEFAULT_SORT: CollectionSort = {
  field: 'updatedAt',
  order: 'desc',
};

const DEFAULT_FILTERS: CollectionFilters = {};

interface CollectionsStore extends CollectionsState {
  actions: CollectionsActions;
}

/**
 * Internal store - not exported directly
 */
const useCollectionsStoreInternal = create<CollectionsStore>()(
  subscribeWithSelector((set) => ({
    // State
    selectedCollectionId: null,
    filters: DEFAULT_FILTERS,
    sort: DEFAULT_SORT,

    // Actions namespace
    actions: {
      setSelectedCollection: (id: string | null) => set({ selectedCollectionId: id }),

      setFilters: (filters: Partial<CollectionFilters>) =>
        set((state) => ({
          filters: { ...state.filters, ...filters },
        })),

      setSort: (sort: CollectionSort) => set({ sort }),

      resetFilters: () =>
        set({
          filters: DEFAULT_FILTERS,
          sort: DEFAULT_SORT,
        }),
    },
  }))
);

// PUBLIC API - Atomic Selectors

/**
 * Get the currently selected collection ID
 */
export const useSelectedCollectionId = () =>
  useCollectionsStoreInternal((s) => s.selectedCollectionId);

/**
 * Get the current collection filters
 */
export const useCollectionFilters = () => useCollectionsStoreInternal((s) => s.filters);

/**
 * Get the current collection sort configuration
 */
export const useCollectionSort = () => useCollectionsStoreInternal((s) => s.sort);

/**
 * Get all collections actions
 */
export const useCollectionsActions = () => useCollectionsStoreInternal((s) => s.actions);
