/**
 * Collections Feature - Public Exports
 *
 * This module exports all public components, hooks, and types
 * for the collections feature.
 */

// API Hooks
export {
  collectionQueryKeys,
  useCollections,
  useInfiniteCollections,
  useCollection,
  useCreateCollection,
  useUpdateCollection,
  useDeleteCollection,
  // Assets
  useCollectionItems,
  useAddItemToCollection,
  useRemoveItemFromCollection,
  useReplaceCollectionItem,
  useReorderCollectionItem,
  useBulkAddItemsToCollection,
  useBulkRemoveItemsFromCollection,
  useReincludeItem,
  MAX_BULK_ITEMS,
  // Hierarchy
  useCollectionChildren,
  useCollectionAncestors,
  useMoveCollection,
  // Members (people access / sharing)
  useCollectionMembers,
  useAddCollectionMemberShare,
  useRemoveCollectionMemberShare,
  // Favorites
  useFavoriteCollections,
  useToggleCollectionFavorite,
  // Dynamic rules
  useCollectionRules,
  useCreateCollectionRule,
  useDeleteCollectionRule,
  // Types
  useCollectionTypes,
  useCreateCollectionType,
  useDeleteCollectionType,
  // Team ownership
  useTransferCollectionOwnership,
} from './api';

export type {
  BulkAddResult,
  RemoveResult,
  CollectionItem,
  CollectionItemInput,
  CollectionMember,
  CollectionPermission,
  CollectionRule,
  CollectionType,
  RuleCondition,
  RuleOperator,
} from './api';

// Hooks
export { useFilteredCollections, useSelectedCollection, useCollectionSelection } from './hooks';
export { useCollectionCovers, useCollectionCover } from './hooks/useCollectionCovers';
export type { CollectionWithCover } from './hooks/useCollectionCovers';

// Store
export {
  useSelectedCollectionId,
  useCollectionFilters,
  useCollectionSort,
  useCollectionsActions,
} from './store';

// Context

// Types
export type {
  Collection,
  CollectionOwner,
  CreateCollectionParams,
  UpdateCollectionParams,
  CollectionFilters,
  CollectionSortField,
  CollectionSortOrder,
  CollectionSort,
  CollectionsState,
  CollectionsActions,
} from './types';

// Detail screen — the contents of one collection.
export { CollectionDetailRoute } from './CollectionDetailRoute';
