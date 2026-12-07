/**
 * Assets Feature
 *
 * Core asset management functionality using the unified API client.
 */

// API hooks
export {
  // Query keys
  assetQueryKeys,
  keys,
  // CRUD hooks
  useAsset,
  useCreateAsset,
  useDeleteAsset,
  // Version hooks
  useAssetVersions,
  useRestoreAssetVersion,
  // Sharing hooks
  useAssetShareLinks,
  useCreateShareLink,
  useRevokeShareLink,
  // Action hooks
  usePublishAsset,
  useArchiveAsset,
  useRestoreAsset,
  useDuplicateAsset,
  useMoveAssetToCollection,
  // Bulk operations
  useBulkDeleteAssets,
  useBulkMoveToCollection,
  // Utilities
  prefetchAsset,
  invalidateAssets,
  invalidateAssetLists,
  setAssetData,
} from './api';

// Types
export type {
  Asset,
  AssetType,
  AssetStatus,
  AssetPermissions,
  AssetFilters,
  AssetSort,
  CreateAssetInput,
  UpdateAssetInput,
  AssetVersion,
  AssetShareLink,
  CreateShareLinkInput,
} from './types';
