/**
 * Collections API: one file per route group, all on the shared query-key factory.
 *
 * - `collections`: CRUD (createResourceHooks), move, recover, children, ancestors
 * - `items`: cursor-paged items, excluded items, add/remove/move/restore, by-item lookup
 * - `grants`: grants, inheritance, ownership, move preview, people picker
 * - `rules`: rule rows and their state
 * - `cover`: cover slots and credits
 * - `collectionTypes`: the one collection-types hook set
 * - `actions`: run a type action
 * - `favorites`, `admin`
 * - `hydration`: batch hydration over `assets/resolve` and `entities/batch-get`
 */

export { collectionKeys, collectionTypeKeys } from './keys';
export { isSettingUp } from './newCollections';
export { addFailureReasonKeys } from './itemFailures';
export type { ItemsKeyParams } from './keys';

export {
  COLLECTIONS_PAGE_SIZE,
  fetchCollectionChildren,
  invalidateCollectionListViews,
  prefetchCollection,
  setCollectionData,
  useCollection,
  useCollectionAncestors,
  useCollectionChildren,
  useCollections,
  useCreateCollection,
  useDeleteCollection,
  useInfiniteCollections,
  useMoveCollection,
  useRecoverCollection,
  useUpdateCollection,
  useUpgradeCollectionType,
} from './collections';

export {
  ITEMS_PAGE_SIZE,
  useAddItems,
  useCollectionItems,
  useCollectionsByItem,
  useExcludedItems,
  useMoveItem,
  useRemoveItems,
  useRestoreItem,
} from './items';

export {
  useCollectionGrants,
  useMovePreview,
  usePutGrant,
  useRemoveGrant,
  useSetInheritance,
  useShareablePrincipals,
  useTransferOwner,
} from './grants';

export {
  useBackfillRule,
  useCollectionRules,
  useCreateRule,
  useDeleteRule,
  usePreviewRule,
  useRuleFields,
  useUpdateRule,
} from './rules';

export { useCoverCredits, useResetCover, useSetCover } from './cover';

export {
  useCollectionType,
  useCollectionTypeSchema,
  useCollectionTypes,
  useCreateCollectionType,
  useDeleteCollectionType,
  useUpdateCollectionType,
} from './collectionTypes';

export { useRunCollectionAction } from './actions';

export {
  useFavoriteCollectionIds,
  useFavoriteCollections,
  useSetCollectionFavorite,
} from './favorites';

export { useOrphanedCollections, useReassignCollection } from './admin';

export {
  ASSET_RESOLVE_CHUNK,
  ENTITY_BATCH_CHUNK,
  HYDRATION_PAGE_ITEMS,
  buildHydrationMap,
  chunk,
  fetchHydrationEntries,
  planHydration,
  useHydratedItem,
  useHydratedItems,
} from './hydration';
