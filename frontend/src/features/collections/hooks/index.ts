/**
 * Collections Feature - Custom Hooks
 *
 * Hooks that combine store state with API queries.
 */

import { useCollections, useCollection } from '../api';
import {
  useSelectedCollectionId,
  useCollectionFilters,
  useCollectionSort,
  useCollectionsActions,
} from '../store';

/**
 * Hook to get collections with current filters and sort from store
 */
export function useFilteredCollections() {
  const filters = useCollectionFilters();
  const sort = useCollectionSort();

  // Merge filters with sort parameters for the API call
  return useCollections({
    ...filters,
    sortBy: sort.field,
    sortOrder: sort.order,
  });
}

/**
 * Hook to get the currently selected collection
 */
export function useSelectedCollection() {
  const selectedId = useSelectedCollectionId();
  return useCollection(selectedId);
}

/**
 * Hook to manage collection selection
 */
export function useCollectionSelection() {
  const selectedId = useSelectedCollectionId();
  const { setSelectedCollection } = useCollectionsActions();

  return {
    selectedId,
    select: setSelectedCollection,
    clear: () => setSelectedCollection(null),
  };
}
