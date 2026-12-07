/**
 * File Browser Feature - Custom Hooks
 *
 * Hooks that combine store state with API queries.
 */

import { useFolderContents, useFileItem } from '../api';
import {
  useCurrentFolderId,
  useSelectedItems,
  useFileBrowserFilters,
  useFileBrowserSort,
  useFileBrowserActions,
} from '../store';

/**
 * Hook to get current folder contents with filters and sort from store
 */
export function useCurrentFolderContents() {
  const folderId = useCurrentFolderId();
  const filters = useFileBrowserFilters();
  const sort = useFileBrowserSort();

  return useFolderContents(folderId, filters, sort);
}

/**
 * Hook to manage item selection
 */
export function useItemSelection() {
  const selectedItems = useSelectedItems();
  const { selectItem, deselectItem, toggleItemSelection, selectAll, clearSelection } =
    useFileBrowserActions();

  return {
    selectedItems,
    selectedCount: selectedItems.length,
    isSelected: (itemId: string) => selectedItems.includes(itemId),
    select: selectItem,
    deselect: deselectItem,
    toggle: toggleItemSelection,
    selectAll,
    clear: clearSelection,
  };
}

/**
 * Hook to navigate folders
 */
export function useFolderNavigation() {
  const currentFolderId = useCurrentFolderId();
  const { navigateToFolder, setBreadcrumbs } = useFileBrowserActions();

  return {
    currentFolderId,
    navigateTo: navigateToFolder,
    navigateToRoot: () => navigateToFolder(null),
    setBreadcrumbs,
  };
}

/**
 * Hook to get details of a selected item
 */
export function useSelectedItemDetails() {
  const selectedItems = useSelectedItems();
  const firstSelectedId = selectedItems.length === 1 ? selectedItems[0] : null;

  return useFileItem(firstSelectedId);
}
