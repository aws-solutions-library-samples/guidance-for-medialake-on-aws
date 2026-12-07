/**
 * Collections API Hooks
 *
 * React Query hooks for collection CRUD operations.
 * Uses the unified API client and resource hooks factory.
 */

import { useCallback } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { createResourceHooks, createQueryKeys, api, type ApiItemsResponse } from '@/shared/api';
import { DEFAULT_ART_SLOT, type ArtSlot, type BakedArt } from '@/shared/imaging/art-bake';
import type { Provenance, Ref } from '@/shared/types/ref';
import type {
  Collection,
  CreateCollectionParams,
  UpdateCollectionParams,
  CollectionFilters,
} from '../types';

// Query Keys

/**
 * Query key factory for collections.
 * Use these keys for cache invalidation and query matching.
 *
 * @example
 * ```ts
 * // Invalidate all collection lists
 * queryClient.invalidateQueries({ queryKey: collectionQueryKeys.lists() });
 *
 * // Invalidate specific collection
 * queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(id) });
 * ```
 */
export const collectionQueryKeys = createQueryKeys<CollectionFilters>('collections');

// Resource Hooks

/**
 * Generated CRUD hooks for collections.
 */
const collectionHooks = createResourceHooks<
  Collection,
  CreateCollectionParams,
  UpdateCollectionParams,
  CollectionFilters
>({
  name: 'Collection',
  basePath: 'collections',
  keys: collectionQueryKeys,
  keyField: 'collectionId',
  // The API exposes PUT /collections/{id}; there is no PATCH route. The factory
  // defaults to PATCH, so every update was rejected at API Gateway before it ever
  // reached the Lambda -- the rename silently did nothing and nothing appeared in
  // the service logs to explain why.
  updateMethod: 'put',
  staleTime: 5 * 60 * 1000, // 5 minutes
  optimisticUpdates: true,
  defaultPageSize: 20,
});

// Exported Hooks

/**
 * Fetch collections list with optional filters.
 *
 * @param filters - Optional filters (visibility, search, etc.)
 * @param options - Additional React Query options
 *
 * @example
 * ```tsx
 * const { data, isLoading, error } = useCollections({
 *   visibility: 'public',
 * });
 * ```
 */
export const useCollections = collectionHooks.useList;

/**
 * Fetch collections with infinite scroll pagination.
 *
 * @param filters - Optional filters
 * @param options - Options including pageSize
 *
 * @example
 * ```tsx
 * const {
 *   data,
 *   fetchNextPage,
 *   hasNextPage,
 *   isFetchingNextPage,
 * } = useInfiniteCollections({ visibility: 'public' });
 * ```
 */
export const useInfiniteCollections = collectionHooks.useInfiniteList;

/**
 * Fetch a single collection by ID.
 *
 * @param id - Collection ID (null/undefined disables the query)
 * @param options - Additional React Query options
 *
 * @example
 * ```tsx
 * const { data: collection, isLoading } = useCollection(collectionId);
 * ```
 */
export const useCollection = collectionHooks.useDetail;

/**
 * Create a new collection.
 *
 * @example
 * ```tsx
 * const createCollection = useCreateCollection();
 *
 * const handleCreate = () => {
 *   createCollection.mutate({
 *     name: 'My Collection',
 *     description: 'A new collection',
 *     visibility: 'private',
 *   });
 * };
 * ```
 */
export const useCreateCollection = collectionHooks.useCreate;

/**
 * Update an existing collection.
 *
 * @example
 * ```tsx
 * const updateCollection = useUpdateCollection();
 *
 * const handleUpdate = () => {
 *   updateCollection.mutate({
 *     id: collectionId,
 *     data: { name: 'Updated Name' },
 *   });
 * };
 * ```
 */
export const useUpdateCollection = collectionHooks.useUpdate;

/**
 * Delete a collection.
 *
 * @example
 * ```tsx
 * const deleteCollection = useDeleteCollection();
 *
 * const handleDelete = () => {
 *   deleteCollection.mutate(collectionId);
 * };
 * ```
 */
export const useDeleteCollection = collectionHooks.useDelete;

// Collection Assets Hooks

/**
 * An item of a collection: a platform reference — a whole asset or
 * an asset segment — with provenance and a play-order position.
 */
export interface CollectionItem {
  ref: Ref;
  refKey: string;
  provenance?: Provenance[];
  addedAt: string;
  addedBy: string;
  addedVia?: string;
  position: number;
}

/** What a caller sends to add an item. */
export interface CollectionItemInput {
  ref: Ref;
  provenance?: Provenance[];
}

const itemsKey = (collectionId: string) =>
  [...collectionQueryKeys.detail(collectionId), 'items'] as const;

/**
 * Fetch a collection's items in PLAY ORDER (`position`, then key).
 *
 * @example
 * ```tsx
 * const { data: items } = useCollectionItems(collectionId);
 * ```
 */
export function useCollectionItems(collectionId: string | null | undefined) {
  return useQuery({
    queryKey: itemsKey(collectionId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<CollectionItem>>(
        `collections/${collectionId}/items?ordered=true`
      );
      return response.data.items;
    },
    enabled: !!collectionId,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Add one item to a collection. Idempotent — re-adding is not an error.
 *
 * @example
 * ```tsx
 * const addItem = useAddItemToCollection();
 * addItem.mutate({ collectionId: 'col-123', item: { ref: { kind: 'asset', assetId: 'a' } } });
 * ```
 */
export function useAddItemToCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      item,
    }: {
      collectionId: string;
      item: CollectionItemInput;
    }) => {
      await api.post(`collections/${collectionId}/items`, item);
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: itemsKey(collectionId) });
      // Invalidate collection detail (item count may change)
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
    },
  });
}

/**
 * Set a collection's cover art from already-baked bytes.
 *
 * The bytes are cropped and encoded in the browser (`@/shared/imaging/art-bake`)
 * and ride inline as base64. Deliberately NOT a presigned upload: `/uploads`
 * presigns into the connector-watched intake bucket, and that watching exists to
 * MINT a catalog asset — the opposite of what cover art is.
 *
 * Invalidates the list as well as the detail, because the card a user is looking
 * at is rendered from the list query and the whole point of the write is that the
 * card changes.
 *
 * @example
 * ```tsx
 * const setCoverArt = useSetCollectionCoverArt();
 * const baked = await bakeArt(file, rect);
 * await setCoverArt.mutateAsync({ collectionId, slot: 'poster', baked });
 * ```
 */
export function useSetCollectionCoverArt() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      slot = DEFAULT_ART_SLOT,
      baked,
      sourceAssetId,
      attribution,
    }: {
      collectionId: string;
      slot?: ArtSlot;
      baked: BakedArt;
      /** Set when the art was baked from an asset already in the library. */
      sourceAssetId?: string;
      attribution?: Record<string, unknown>;
    }) => {
      const response = await api.put<{ data: Collection }>(
        `collections/${collectionId}/cover-art/${slot}`,
        {
          imageBase64: baked.imageBase64,
          crop: baked.crop,
          ...(sourceAssetId ? { sourceAssetId } : {}),
          ...(attribution ? { attribution } : {}),
        }
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.lists() });
    },
  });
}

/**
 * Clear a collection's cover art.
 *
 * The stored object is not deleted server-side — it is tagged and reclaimed after
 * the retention window, so an accidental removal is recoverable.
 */
export function useClearCollectionCoverArt() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      slot = DEFAULT_ART_SLOT,
    }: {
      collectionId: string;
      slot?: ArtSlot;
    }) => {
      const response = await api.delete<{ data: Collection }>(
        `collections/${collectionId}/cover-art/${slot}`
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.lists() });
    },
  });
}

/**
 * Remove an item from a collection by its canonical key.
 *
 * @example
 * ```tsx
 * const removeItem = useRemoveItemFromCollection();
 * removeItem.mutate({ collectionId: 'col-123', refKey: 'ASSET#asset-456' });
 * ```
 */
export function useRemoveItemFromCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ collectionId, refKey }: { collectionId: string; refKey: string }) => {
      await api.delete(`collections/${collectionId}/items/${encodeURIComponent(refKey)}`);
    },
    onMutate: async ({ collectionId, refKey }) => {
      // Cancel in-flight queries
      await queryClient.cancelQueries({ queryKey: itemsKey(collectionId) });

      // Snapshot for rollback
      const previousItems = queryClient.getQueryData<CollectionItem[]>(itemsKey(collectionId));

      // Optimistic remove
      if (previousItems) {
        queryClient.setQueryData(
          itemsKey(collectionId),
          previousItems.filter((i) => i.refKey !== refKey)
        );
      }

      return { previousItems };
    },
    onError: (_error, { collectionId }, context) => {
      // Rollback on error
      if (context?.previousItems) {
        queryClient.setQueryData(itemsKey(collectionId), context.previousItems);
      }
    },
    onSuccess: (_data, { collectionId }) => {
      // Invalidate collection detail
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
    },
  });
}

/**
 * Change an item's extent: the new item takes the old one's position.
 */
export function useReplaceCollectionItem() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      refKey,
      item,
    }: {
      collectionId: string;
      refKey: string;
      item: CollectionItemInput;
    }) => {
      const response = await api.put<{ data: CollectionItem }>(
        `collections/${collectionId}/items/${encodeURIComponent(refKey)}`,
        item
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: itemsKey(collectionId) });
    },
  });
}

/**
 * Move an item between two neighbours (`after` / `before` are item keys; either may be
 * omitted for the start/end). Returns the collection in play order.
 */
export function useReorderCollectionItem() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      refKey,
      after,
      before,
    }: {
      collectionId: string;
      refKey: string;
      after?: string | null;
      before?: string | null;
    }) => {
      const response = await api.post<{ data: { items: CollectionItem[] } }>(
        `collections/${collectionId}/items/${encodeURIComponent(refKey)}/position`,
        { after: after ?? null, before: before ?? null }
      );
      return response.data.items;
    },
    onSuccess: (items, { collectionId }) => {
      queryClient.setQueryData(itemsKey(collectionId), items);
    },
  });
}

// Collection Member (sharing) Hooks
// A "member" is a user OR team the collection is shared with, carrying a
// permission level. Persisted as the shared_with_users / shared_with_teams maps
// on the core row. Surfaced as "users" in the UI.
//
// The single implementation for these endpoints is the `*MemberShare` pair
// below (useCollectionMembers / useAddCollectionMemberShare /
// useRemoveCollectionMemberShare). An earlier duplicate pair was removed: two
// hooks pointing at the same endpoint with different payload shapes and
// different cache invalidation is a correctness hazard, not a convenience.

// Bulk Item Hooks

/** Per-item outcome of a bulk add. */
export interface BulkAddResult {
  added: {
    count: number;
    items: Array<{ ref: Ref; refKey: string; addedAt: string; position: number }>;
  };
  skipped: { count: number; items: Array<{ refKey: string; reason: string }> };
  failed: { count: number; items: Array<{ refKey: string; error: string }> };
}

/** Outcome of a removal, including any rule-exclusion tombstones written. */
export interface RemoveResult {
  removed: string[];
  removedCount: number;
  notFound: string[];
  /**
   * Rule-added items that were removed manually. These are tombstoned so the
   * rule evaluator will not re-add them — use `useReincludeItem` to undo.
   */
  excludedFromRules: string[];
}

/** The backend caps a bulk operation at 100 items. */
export const MAX_BULK_ITEMS = 100;

/**
 * Add up to 100 items to a collection in one call.
 *
 * Adds are idempotent: an item already in the collection is reported under
 * `skipped` rather than erroring the whole batch.
 */
export function useBulkAddItemsToCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      items,
    }: {
      collectionId: string;
      items: CollectionItemInput[];
    }) => {
      const response = await api.post<{ data: BulkAddResult }>(
        `collections/${collectionId}/items/bulk`,
        { items }
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: itemsKey(collectionId) });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
    },
  });
}

/**
 * Remove up to 100 items from a collection in one call.
 *
 * Removing a rule-added item writes an exclusion tombstone so the evaluator
 * never re-adds it.
 */
export function useBulkRemoveItemsFromCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ collectionId, refKeys }: { collectionId: string; refKeys: string[] }) => {
      const response = await api.delete<{ data: RemoveResult }>(
        `collections/${collectionId}/items/bulk`,
        { refKeys }
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: itemsKey(collectionId) });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
    },
  });
}

/**
 * Clear a rule-exclusion tombstone so dynamic rules may re-add the item.
 */
export function useReincludeItem() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ collectionId, refKey }: { collectionId: string; refKey: string }) => {
      await api.post(
        `collections/${collectionId}/items/${encodeURIComponent(refKey)}/reinclude`,
        {}
      );
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: itemsKey(collectionId) });
    },
  });
}

// Hierarchy Hooks

/** Direct children of a collection. */
export function useCollectionChildren(collectionId: string | null | undefined) {
  return useQuery({
    queryKey: [...collectionQueryKeys.detail(collectionId ?? ''), 'children'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<Collection>>(
        `collections/${collectionId}/children`
      );
      return response.data.items;
    },
    enabled: !!collectionId,
    staleTime: 5 * 60 * 1000,
  });
}

/** Root→parent chain, for breadcrumbs. */
export function useCollectionAncestors(collectionId: string | null | undefined) {
  return useQuery({
    queryKey: [...collectionQueryKeys.detail(collectionId ?? ''), 'ancestors'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<Collection>>(
        `collections/${collectionId}/ancestors`
      );
      return response.data.items;
    },
    enabled: !!collectionId,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Re-parent a collection. Pass `parentCollectionId: null` to move it to the root.
 *
 * Large subtrees are re-indexed asynchronously, so search results may lag the
 * move briefly.
 */
export function useMoveCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      parentCollectionId,
    }: {
      collectionId: string;
      parentCollectionId: string | null;
    }) => {
      const response = await api.put<{ data: Collection }>(`collections/${collectionId}/parent`, {
        parentCollectionId,
      });
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.all });
    },
  });
}

// Member (sharing) Hooks

/** A user or team a collection is shared with, plus its permission level. */
export interface CollectionMember {
  principalId: string;
  principalType: 'user' | 'team';
  permission: CollectionPermission;
  sharedBy: string;
  sharedAt: string;
  expiresAt?: string | null;
}

export type CollectionPermission = 'viewer' | 'contributor' | 'editor' | 'admin';

/** The users and teams a collection is shared with. */
export function useCollectionMembers(collectionId: string | null | undefined) {
  return useQuery({
    queryKey: [...collectionQueryKeys.detail(collectionId ?? ''), 'members'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<CollectionMember>>(
        `collections/${collectionId}/members`
      );
      return response.data.items;
    },
    enabled: !!collectionId,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Share a collection with a user or team (or change an existing permission).
 *
 * Note a shared `admin` can manage members but still cannot delete the
 * collection or transfer its ownership.
 */
export function useAddCollectionMemberShare() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      principalId,
      principalType = 'user',
      permission = 'viewer',
      expiresAt,
    }: {
      collectionId: string;
      principalId: string;
      principalType?: 'user' | 'team';
      permission?: CollectionPermission;
      expiresAt?: string | null;
    }) => {
      const response = await api.post<{ data: CollectionMember }>(
        `collections/${collectionId}/members`,
        { principalId, principalType, permission, expiresAt }
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({
        queryKey: [...collectionQueryKeys.detail(collectionId), 'members'],
      });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
    },
  });
}

/** Revoke a user's or team's access. A principal may always remove itself. */
export function useRemoveCollectionMemberShare() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      principalId,
    }: {
      collectionId: string;
      principalId: string;
    }) => {
      await api.delete(`collections/${collectionId}/members/${principalId}`);
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({
        queryKey: [...collectionQueryKeys.detail(collectionId), 'members'],
      });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
    },
  });
}

// Favorites Hooks

/** The caller's favorite collections. */
export function useFavoriteCollections() {
  return useQuery({
    queryKey: [...collectionQueryKeys.all, 'favorites'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<Collection>>('collections/favorites');
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
  });
}

/** Toggle a collection's favorite state for the calling user. */
export function useToggleCollectionFavorite() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      isFavorite,
    }: {
      collectionId: string;
      isFavorite: boolean;
    }) => {
      if (isFavorite) {
        await api.delete(`collections/${collectionId}/favorite`);
      } else {
        await api.post(`collections/${collectionId}/favorite`, {});
      }
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: [...collectionQueryKeys.all, 'favorites'] });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
    },
  });
}

// Dynamic Rule Hooks

export type RuleOperator =
  'equals' | 'not_equals' | 'contains' | 'in' | 'not_in' | 'gt' | 'gte' | 'lt' | 'lte' | 'exists';

export interface RuleCondition {
  field: string;
  operator: RuleOperator;
  value?: unknown;
}

export interface CollectionRule {
  ruleId: string;
  name: string;
  ruleType: string;
  isActive: boolean;
  conditions: RuleCondition[];
  logicalOperator: 'AND' | 'OR';
  lastEvaluatedAt?: string | null;
  matchCount: number;
}

/** Dynamic-membership rules attached to a collection. */
export function useCollectionRules(collectionId: string | null | undefined) {
  return useQuery({
    queryKey: [...collectionQueryKeys.detail(collectionId ?? ''), 'rules'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<CollectionRule>>(
        `collections/${collectionId}/rules`
      );
      return response.data.items;
    },
    enabled: !!collectionId,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Attach a dynamic-membership rule.
 *
 * Semantic (natural-language) rules are not available yet — they require an
 * embeddings-backed search provider.
 */
export function useCreateCollectionRule() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      ...body
    }: {
      collectionId: string;
      name: string;
      ruleType: string;
      conditions: RuleCondition[];
      logicalOperator?: 'AND' | 'OR';
      isActive?: boolean;
    }) => {
      const response = await api.post<{ data: CollectionRule }>(
        `collections/${collectionId}/rules`,
        body
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({
        queryKey: [...collectionQueryKeys.detail(collectionId), 'rules'],
      });
    },
  });
}

/** Detach a rule. Assets it already added stay in the collection. */
export function useDeleteCollectionRule() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ collectionId, ruleId }: { collectionId: string; ruleId: string }) => {
      await api.delete(`collections/${collectionId}/rules/${ruleId}`);
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({
        queryKey: [...collectionQueryKeys.detail(collectionId), 'rules'],
      });
    },
  });
}

// Collection Type Hooks

export interface CollectionType {
  typeId: string;
  name: string;
  description?: string;
  icon?: string;
  color?: string;
  schemaId?: string;
  allowedAssetTypes?: string[];
  isSystem: boolean;
}

/** All collection types in the tenant (the `default` type is always present). */
export function useCollectionTypes() {
  return useQuery({
    queryKey: ['collection-types'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<CollectionType>>('collection-types');
      return response.data.items;
    },
    staleTime: 10 * 60 * 1000,
  });
}

/** Create a custom collection type. */
export function useCreateCollectionType() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: {
      typeId: string;
      name: string;
      description?: string;
      icon?: string;
      color?: string;
      schemaId?: string;
      allowedAssetTypes?: string[];
    }) => {
      const response = await api.post<{ data: CollectionType }>('collection-types', body);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['collection-types'] });
    },
  });
}

/** Delete a custom collection type. System types and types in use are rejected. */
export function useDeleteCollectionType() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (typeId: string) => {
      await api.delete(`collection-types/${typeId}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['collection-types'] });
    },
  });
}

// Team Ownership Hooks

/**
 * Transfer the collection to another owning team.
 *
 * Requires the same narrow authority as delete (the user owner, the owning
 * team's Owner/Admin, or a tenant admin) plus membership of the target team.
 */
export function useTransferCollectionOwnership() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      targetTeamId,
    }: {
      collectionId: string;
      targetTeamId: string;
    }) => {
      const response = await api.put<{ data: Collection }>(`collections/${collectionId}/team`, {
        targetTeamId,
      });
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.lists() });
    },
  });
}

// Utility Exports

/**
 * Prefetch a collection detail for faster navigation.
 */
export const prefetchCollection = collectionHooks.prefetchDetail;

/**
 * Invalidate all collection queries.
 */
export const invalidateCollections = collectionHooks.invalidateAll;

/**
 * Invalidate all collection list queries.
 */
export const invalidateCollectionLists = collectionHooks.invalidateLists;

/**
 * Set collection data in cache.
 */
export const setCollectionData = collectionHooks.setDetailData;

/**
 * Query keys for external use.
 */
export const keys = collectionHooks.keys;

// Hooks the UI layer needs that the generic factory cannot express

/**
 * Delete a collection, optionally cascading to its sub-collections.
 *
 * The generic `useDeleteCollection` cannot express this: the API refuses to
 * delete a collection that still has children (`400 HAS_CHILDREN`) unless
 * `cascade=true` is passed, so a UI that only ever called the plain delete could
 * never remove a parent. The refusal is deliberate — cascading is destructive and
 * has to be an explicit choice — so the dialog asks first and passes it through.
 */
export function useDeleteCollectionWithCascade() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      cascade = false,
    }: {
      collectionId: string;
      cascade?: boolean;
    }) => {
      await api.delete(`collections/${collectionId}${cascade ? '?cascade=true' : ''}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.all });
    },
  });
}

/** Update a rule's name, predicate, operator or active flag. */
export function useUpdateCollectionRule() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      collectionId,
      ruleId,
      ...body
    }: {
      collectionId: string;
      ruleId: string;
      name?: string;
      ruleType?: string;
      conditions?: RuleCondition[];
      logicalOperator?: 'AND' | 'OR';
      isActive?: boolean;
    }) => {
      const response = await api.put<{ data: CollectionRule }>(
        `collections/${collectionId}/rules/${ruleId}`,
        body
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      queryClient.invalidateQueries({
        queryKey: [...collectionQueryKeys.detail(collectionId), 'rules'],
      });
    },
  });
}

/** What a rule WOULD match, without touching membership. */
export interface RulePreviewResult {
  totalMatches: number;
  sample: string[];
  excludedCount: number;
  /**
   * False when the search backend could not be consulted. The API reports this
   * rather than an empty match set on purpose: an empty set would read as
   * "nothing matches" and, on evaluation, remove every rule-added asset.
   */
  evaluated: boolean;
}

export function usePreviewCollectionRule() {
  return useMutation({
    mutationFn: async ({
      collectionId,
      ruleType,
      conditions,
      logicalOperator,
    }: {
      collectionId: string;
      ruleType: string;
      conditions: RuleCondition[];
      logicalOperator?: 'AND' | 'OR';
    }) => {
      const response = await api.post<{ data: RulePreviewResult }>(
        `collections/${collectionId}/rules/preview`,
        { ruleType, conditions, logicalOperator }
      );
      return response.data;
    },
  });
}

/** Evaluate now — reconcile membership against the rules immediately. */
export interface RuleEvaluateResult {
  added: number;
  removed: number;
  totalMatches: number;
  evaluated: boolean;
}

export function useEvaluateCollectionRules() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ collectionId }: { collectionId: string }) => {
      const response = await api.post<{ data: RuleEvaluateResult }>(
        `collections/${collectionId}/rules/evaluate`,
        {}
      );
      return response.data;
    },
    onSuccess: (_data, { collectionId }) => {
      // Membership and counts both move, so refresh the collection and its items.
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.detail(collectionId) });
      queryClient.invalidateQueries({ queryKey: collectionQueryKeys.lists() });
    },
  });
}

// Share picker directory

/** A user or team a collection can be shared with. */
export interface ShareablePrincipals {
  users: { id: string; name: string; email: string }[];
  teams: { id: string; name: string }[];
  /**
   * True when the tenant has more principals than were returned.
   *
   * Reported so the picker can say the list is partial. Without it a search that
   * misses somebody is indistinguishable from that person not existing.
   */
  truncated?: boolean;
}

/**
 * Query key for the share picker's directory.
 *
 * Not scoped to a collection: the directory is the same for every collection in the
 * tenant, so one cache entry serves the whole session. Keying it per collection
 * would re-fetch on every navigation and defeat the eager load.
 */
export const shareablePrincipalsKey = [...collectionQueryKeys.all, 'shareable-principals'] as const;

const SHAREABLE_PRINCIPALS_PATH = 'collections/shareable-principals';

/**
 * Users and teams the current caller can share a collection with.
 *
 * Served by the Collections Service rather than `GET /users` + `GET /teams`, on
 * purpose: those routes need the tenant-wide `users:list` / `teams:list`
 * administrative capabilities, while sharing needs `collections.members:add`. A
 * collection owner who is not a user administrator would get a 403 from the
 * directory routes and an empty picker — able to share, with nobody to share with.
 * The service performs the directory read on its own identity instead.
 *
 * Long `staleTime`: a tenant's people and teams change on a scale of days, and this
 * is fetched eagerly on every collection open.
 */
export function useShareablePrincipals(options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: shareablePrincipalsKey,
    queryFn: async () => {
      const response = await api.get<{ data: ShareablePrincipals }>(SHAREABLE_PRINCIPALS_PATH);
      return response.data;
    },
    enabled: options?.enabled ?? true,
    staleTime: 15 * 60 * 1000,
    // A caller who cannot share gets a 403 here; retrying cannot change that, and
    // the picker degrades to empty rather than blocking the screen.
    retry: false,
  });
}

/**
 * Warm the share picker's directory.
 *
 * Called when a collection is opened so the list is already in cache by the time
 * someone reaches for the share dialog. `prefetchQuery` is deliberate: it is a
 * no-op when the data is already fresh, so navigating between collections does not
 * re-request it.
 */
export function usePrefetchShareablePrincipals() {
  const queryClient = useQueryClient();

  return useCallback(() => {
    void queryClient.prefetchQuery({
      queryKey: shareablePrincipalsKey,
      queryFn: async () => {
        const response = await api.get<{ data: ShareablePrincipals }>(SHAREABLE_PRINCIPALS_PATH);
        return response.data;
      },
      staleTime: 15 * 60 * 1000,
      retry: false,
    });
  }, [queryClient]);
}

/** One collection cover with its credit, as `GET /collections/art-credits` returns it. */
export interface CollectionArtCreditItem {
  collectionId: string;
  collectionName?: string;
  slot: string;
  mediaPath: string;
  objectKey?: string;
  contentType?: string;
  width?: number;
  height?: number;
  aspect?: string;
  origin?: string;
  createdBy?: string;
  attribution?: {
    creatorName?: string;
    creatorUrl?: string;
    creditLine?: string;
    licenseCode?: string;
    licenseUrl?: string;
    sourcePageUrl?: string;
    attributionRequired?: boolean;
    modifications?: string[];
  };
}

/**
 * Cover art the caller may see, with its credit (presentation-art).
 *
 * The collections half of the tenant-wide credits surface — the entities half is
 * `useArtCredits` in the entities feature. Two requests rather than one because
 * there is no cross-domain read: each domain owns its own table. That also means an
 * outage in one degrades its section rather than blanking the page.
 *
 * `attributedOnly: false` is the provenance audit view, which includes art whose
 * licence obliges nothing.
 *
 * ## Why this follows the cursor
 *
 * The server read is a bounded scan that returns a cursor. Reading only the first
 * page would cap the register at one page and present it as the whole thing — and
 * this register exists to state what licensed material the tenant displays, so
 * under-reporting is the one error that defeats its purpose. So the cursor is
 * followed, up to {@link ART_CREDIT_MAX_PAGES}, and `hasMore` reports honestly
 * when even that was not enough.
 *
 * The page walk is bounded rather than unbounded because this runs on a click: an
 * unbounded loop over a pathological tenant would hang the page with no way out.
 */
export const ART_CREDIT_MAX_PAGES = 20;

export function useCollectionArtCredits(options?: { attributedOnly?: boolean }) {
  const attributedOnly = options?.attributedOnly !== false;
  return useQuery({
    queryKey: [...collectionQueryKeys.all, 'art-credits', attributedOnly] as const,
    queryFn: async () => {
      const items: CollectionArtCreditItem[] = [];
      let cursor: string | null = null;
      let pages = 0;

      do {
        const query = new URLSearchParams({
          attributedOnly: attributedOnly ? 'true' : 'false',
        });
        if (cursor) query.set('cursor', cursor);

        const response: ApiItemsResponse<CollectionArtCreditItem> & {
          data: { pagination?: { nextCursor?: string | null } };
        } = await api.get(`collections/art-credits?${query.toString()}`);

        items.push(...(response.data?.items ?? []));
        cursor = response.data?.pagination?.nextCursor ?? null;
        pages += 1;
      } while (cursor && pages < ART_CREDIT_MAX_PAGES);

      return { items, hasMore: Boolean(cursor) };
    },
    staleTime: 60 * 1000,
    // A caller without collections:read gets a 403; retrying cannot change it, and
    // the credits page degrades to "entities only" rather than failing whole.
    retry: false,
  });
}
