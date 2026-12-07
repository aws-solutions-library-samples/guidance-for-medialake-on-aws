/**
 * File Browser Feature - Type Definitions
 */

/**
 * File system item type
 */
export type FileItemType = 'file' | 'folder';

/**
 * File system item representing a file or folder
 */
export interface FileItem {
  id: string;
  name: string;
  type: FileItemType;
  path: string;
  parentId: string | null;
  size?: number;
  mimeType?: string;
  thumbnailUrl?: string;
  createdAt: string;
  updatedAt: string;
}

/**
 * Folder with children count
 */
export interface FolderItem extends FileItem {
  type: 'folder';
  childCount: number;
}

/**
 * File with asset metadata
 */
export interface AssetFileItem extends FileItem {
  type: 'file';
  assetId: string;
  mimeType: string;
  size: number;
}

/**
 * Breadcrumb item for navigation
 */
export interface BreadcrumbItem {
  id: string;
  name: string;
  path: string;
}

/**
 * File browser view mode
 */
export type FileBrowserViewMode = 'grid' | 'list';

/**
 * File browser sort options
 */
export type FileBrowserSortField = 'name' | 'type' | 'size' | 'updatedAt';
export type FileBrowserSortOrder = 'asc' | 'desc';

export interface FileBrowserSort {
  field: FileBrowserSortField;
  order: FileBrowserSortOrder;
}

/**
 * File browser filter options
 */
export interface FileBrowserFilters {
  search?: string;
  type?: FileItemType;
  mimeTypes?: string[];
}

/**
 * File browser store state
 */
export interface FileBrowserState {
  currentFolderId: string | null;
  selectedItems: string[];
  viewMode: FileBrowserViewMode;
  filters: FileBrowserFilters;
  sort: FileBrowserSort;
  breadcrumbs: BreadcrumbItem[];
}

/**
 * File browser store actions
 */
export interface FileBrowserActions {
  navigateToFolder: (folderId: string | null) => void;
  selectItem: (itemId: string) => void;
  deselectItem: (itemId: string) => void;
  toggleItemSelection: (itemId: string) => void;
  selectAll: (itemIds: string[]) => void;
  clearSelection: () => void;
  setViewMode: (mode: FileBrowserViewMode) => void;
  setFilters: (filters: Partial<FileBrowserFilters>) => void;
  setSort: (sort: FileBrowserSort) => void;
  setBreadcrumbs: (breadcrumbs: BreadcrumbItem[]) => void;
  resetFilters: () => void;
}
