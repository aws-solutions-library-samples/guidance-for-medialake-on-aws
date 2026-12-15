/**
 * Collection CRUD, hierarchy and recovery hooks.
 *
 * `GET/POST/PATCH/DELETE collections[/{id}]` ride `createResourceHooks`; the rest of the
 * group (move, recover, upgrade-type, children, ancestors, paged list) are typed hooks on the
 * same key factory.
 */

import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { createResourceHooks, type ApiError } from '@/shared/api';
import { shouldRetryQuery } from '@/lib/queryClient';
import { useCursorInfiniteList } from '@/shared/api/useCursorInfiniteList';
import type {
  AncestorsResponse,
  Collection,
  CollectionFilters,
  CreateCollectionInput,
  MoveCollectionInput,
  UpdateCollectionInput,
} from '../types';
import { collectionKeys } from './keys';
import { markCollectionCreated, retryWhileSettingUp, settingUpDelay } from './newCollections';
import { fetchPage, getData, sendData } from './http';

/** Default page size for list and children pages. */
export const COLLECTIONS_PAGE_SIZE = 50;

const collectionHooks = createResourceHooks<
  Collection,
  CreateCollectionInput,
  UpdateCollectionInput,
  CollectionFilters
>({
  name: 'Collection',
  basePath: 'collections',
  keys: collectionKeys,
  keyField: 'id',
  // The route is PATCH with `expectedVersion`. The optimistic patch would merge that token
  // into the cached row, so the cache is refreshed from the response instead.
  updateMethod: 'patch',
  optimisticUpdates: false,
  staleTime: 60 * 1000,
});

/** First page of the list, as an array. */
export const useCollections = collectionHooks.useList;
/** One collection. A refusal of one this client just created is retried (it is setting up). */
export function useCollection(id: string | null | undefined) {
  return collectionHooks.useDetail(id, {
    retry: retryWhileSettingUp(id, shouldRetryQuery),
    retryDelay: settingUpDelay,
  });
}

/** Creates a collection and remembers its id, so reads in the first moments are retried. */
export function useCreateCollection(
  options?: Parameters<typeof collectionHooks.useCreate>[0]
): ReturnType<typeof collectionHooks.useCreate> {
  return collectionHooks.useCreate({
    ...options,
    onSuccess: (created, variables, context, mutation) => {
      markCollectionCreated(created.id);
      return options?.onSuccess?.(created, variables, context, mutation);
    },
  });
}
/** Variables are `{ id, data }` where `data` carries `expectedVersion`. */
export const useUpdateCollection = collectionHooks.useUpdate;
/** Soft-deletes the collection and its subtree; `recover` undoes it. */
export const useDeleteCollection = collectionHooks.useDelete;
export const prefetchCollection = collectionHooks.prefetchDetail;
export const setCollectionData = collectionHooks.setDetailData;

/** Every cached view that lists collections: the main list, children, favorites, orphans. */
export function invalidateCollectionListViews(queryClient: QueryClient): Promise<void[]> {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: collectionKeys.lists() }),
    queryClient.invalidateQueries({ queryKey: collectionKeys.allChildren() }),
    queryClient.invalidateQueries({ queryKey: collectionKeys.favorites() }),
    queryClient.invalidateQueries({ queryKey: collectionKeys.orphaned() }),
  ]);
}

/** The list read a page at a time with `limit` and an opaque `cursor`. */
export function useInfiniteCollections(
  filters: CollectionFilters = {},
  options: { enabled?: boolean } = {}
) {
  const { limit = COLLECTIONS_PAGE_SIZE, ...rest } = filters;
  return useCursorInfiniteList<Collection>({
    queryKey: collectionKeys.list(filters),
    fetchPage: (cursor) => fetchPage<Collection>('collections', { ...rest, limit }, cursor),
    enabled: options.enabled,
    staleTime: 60 * 1000,
  });
}

/** One page of a parent's direct children, for the lazy tree. */
export function fetchCollectionChildren(
  parentId: string,
  options: { cursor?: string; limit?: number } = {}
) {
  return fetchPage<Collection>(
    `collections/${parentId}/children`,
    { limit: options.limit ?? COLLECTIONS_PAGE_SIZE },
    options.cursor
  );
}

/** Direct children of a collection, paged by cursor. */
export function useCollectionChildren(
  parentId: string | null | undefined,
  options: { limit?: number; enabled?: boolean } = {}
) {
  return useCursorInfiniteList<Collection>({
    queryKey: collectionKeys.children(parentId ?? ''),
    fetchPage: (cursor) =>
      fetchCollectionChildren(parentId ?? '', { cursor, limit: options.limit }),
    enabled: Boolean(parentId) && (options.enabled ?? true),
    staleTime: 60 * 1000,
    retry: retryWhileSettingUp(parentId, shouldRetryQuery),
    retryDelay: settingUpDelay,
  });
}

/** Readable ancestors, root first. */
export function useCollectionAncestors(collectionId: string | null | undefined) {
  return useQuery<Collection[], ApiError>({
    queryKey: collectionKeys.ancestors(collectionId ?? ''),
    queryFn: async ({ signal }) =>
      (await getData<AncestorsResponse>(`collections/${collectionId}/ancestors`, signal)).items,
    enabled: Boolean(collectionId),
    staleTime: 60 * 1000,
    retry: retryWhileSettingUp(collectionId, shouldRetryQuery),
    retryDelay: settingUpDelay,
  });
}

/** Re-parent a collection. `parentId: null` moves it to the root. */
export function useMoveCollection() {
  const queryClient = useQueryClient();
  return useMutation<Collection, ApiError, { id: string; data: MoveCollectionInput }>({
    mutationFn: ({ id, data }) => sendData<Collection>('post', `collections/${id}/move`, data),
    onSuccess: async (collection) => {
      setCollectionData(queryClient, collection.id, collection);
      // A move changes ancestors, paths and inherited access of the whole subtree.
      await queryClient.invalidateQueries({ queryKey: collectionKeys.all });
    },
  });
}

/** Recover a deleted root; its subtree comes back with it. */
export function useRecoverCollection() {
  const queryClient = useQueryClient();
  return useMutation<Collection, ApiError, string>({
    mutationFn: (id) => sendData<Collection>('post', `collections/${id}/recover`),
    onSuccess: async (collection) => {
      setCollectionData(queryClient, collection.id, collection);
      await invalidateCollectionListViews(queryClient);
    },
  });
}

/** Validate against the type's newer block major and adopt it. */
export function useUpgradeCollectionType() {
  const queryClient = useQueryClient();
  return useMutation<Collection, ApiError, { id: string; major: number; expectedVersion?: number }>(
    {
      mutationFn: ({ id, major, expectedVersion }) =>
        sendData<Collection>('post', `collections/${id}/upgrade-type`, { major, expectedVersion }),
      onSuccess: (collection) => setCollectionData(queryClient, collection.id, collection),
    }
  );
}
