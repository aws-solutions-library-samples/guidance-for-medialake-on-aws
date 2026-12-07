/**
 * File Browser Feature - Zustand Store
 *
 * Follows the atomic selector pattern with actions namespace.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import type {
  FileBrowserState,
  FileBrowserActions,
  FileBrowserViewMode,
  FileBrowserFilters,
  FileBrowserSort,
  BreadcrumbItem,
} from '../types';

const DEFAULT_SORT: FileBrowserSort = {
  field: 'name',
  order: 'asc',
};

const DEFAULT_FILTERS: FileBrowserFilters = {};

interface FileBrowserStore extends FileBrowserState {
  actions: FileBrowserActions;
}

/**
 * Internal store - not exported directly
 */
const useFileBrowserStoreInternal = create<FileBrowserStore>()(
  subscribeWithSelector((set) => ({
    // State
    currentFolderId: null,
    selectedItems: [],
    viewMode: 'grid',
    filters: DEFAULT_FILTERS,
    sort: DEFAULT_SORT,
    breadcrumbs: [],

    // Actions namespace
    actions: {
      navigateToFolder: (folderId: string | null) =>
        set({
          currentFolderId: folderId,
          selectedItems: [], // Clear selection on navigation
        }),

      selectItem: (itemId: string) =>
        set((state) => ({
          selectedItems: state.selectedItems.includes(itemId)
            ? state.selectedItems
            : [...state.selectedItems, itemId],
        })),

      deselectItem: (itemId: string) =>
        set((state) => ({
          selectedItems: state.selectedItems.filter((id) => id !== itemId),
        })),

      toggleItemSelection: (itemId: string) =>
        set((state) => ({
          selectedItems: state.selectedItems.includes(itemId)
            ? state.selectedItems.filter((id) => id !== itemId)
            : [...state.selectedItems, itemId],
        })),

      selectAll: (itemIds: string[]) => set({ selectedItems: itemIds }),

      clearSelection: () => set({ selectedItems: [] }),

      setViewMode: (mode: FileBrowserViewMode) => set({ viewMode: mode }),

      setFilters: (filters: Partial<FileBrowserFilters>) =>
        set((state) => ({
          filters: { ...state.filters, ...filters },
        })),

      setSort: (sort: FileBrowserSort) => set({ sort }),

      setBreadcrumbs: (breadcrumbs: BreadcrumbItem[]) => set({ breadcrumbs }),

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
 * Get the current folder ID
 */
export const useCurrentFolderId = () => useFileBrowserStoreInternal((s) => s.currentFolderId);

/**
 * Get the selected item IDs
 */
export const useSelectedItems = () => useFileBrowserStoreInternal((s) => s.selectedItems);

/**
 * Get the current view mode
 */
export const useFileBrowserViewMode = () => useFileBrowserStoreInternal((s) => s.viewMode);

/**
 * Get the current filters
 */
export const useFileBrowserFilters = () => useFileBrowserStoreInternal((s) => s.filters);

/**
 * Get the current sort configuration
 */
export const useFileBrowserSort = () => useFileBrowserStoreInternal((s) => s.sort);

/**
 * Get the current breadcrumbs
 */
export const useBreadcrumbs = () => useFileBrowserStoreInternal((s) => s.breadcrumbs);

/**
 * Get all file browser actions
 */
export const useFileBrowserActions = () => useFileBrowserStoreInternal((s) => s.actions);
