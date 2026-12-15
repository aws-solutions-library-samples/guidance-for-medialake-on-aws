/**
 * Item hooks: the cursor-paged list, the excluded list, add, remove, reorder, restore and the
 * by-item reverse lookup.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { ApiError } from '@/shared/api';
import { useCursorInfiniteList } from '@/shared/api/useCursorInfiniteList';
import type {
  AddItemsInput,
  BulkItemsResponse,
  ByItemQuery,
  ByItemResponse,
  CollectionItemListEntry,
  MoveItemInput,
  RemoveItemsInput,
  SingleItemResponse,
} from '../types';
import { MAX_ITEMS_PER_CALL } from '../types';
import { COUNTS_SETTLE_MS, applyItemCountDelta } from './countsCache';
import { shouldRetryQuery } from '@/lib/queryClient';
import { collectionKeys } from './keys';
import { retryWhileSettingUp, settingUpDelay } from './newCollections';
import { encodeRefKey, fetchPage, getData, queryString, sendData } from './http';

/** Items per page. The server applies its own cap. */
export const ITEMS_PAGE_SIZE = 100;

/** Items of a collection by order key, a cursor page at a time. */
export function useCollectionItems(
  collectionId: string | null | undefined,
  options: { limit?: number; excluded?: boolean; enabled?: boolean } = {}
) {
  const { limit = ITEMS_PAGE_SIZE, excluded = false, enabled = true } = options;
  const suffix = excluded ? '/excluded' : '';
  return useCursorInfiniteList<CollectionItemListEntry>({
    queryKey: collectionKeys.itemsPage(collectionId ?? '', { limit, excluded }),
    fetchPage: (cursor) =>
      fetchPage<CollectionItemListEntry>(
        `collections/${collectionId}/items${suffix}`,
        { limit },
        cursor
      ),
    enabled: Boolean(collectionId) && enabled,
    staleTime: 30 * 1000,
    retry: retryWhileSettingUp(collectionId, shouldRetryQuery),
    retryDelay: settingUpDelay,
  });
}

/** Items removed by hand that a rule still matches ("Removed by you"). */
export function useExcludedItems(
  collectionId: string | null | undefined,
  options: { limit?: number; enabled?: boolean } = {}
) {
  return useCollectionItems(collectionId, { ...options, excluded: true });
}

/** The readable collections that hold an asset or an entity (at most 100). */
export function useCollectionsByItem(
  query: ByItemQuery | null | undefined,
  options: { enabled?: boolean } = {}
) {
  return useQuery<ByItemResponse, ApiError>({
    queryKey: collectionKeys.byItem(query ?? { kind: 'asset', id: '' }),
    queryFn: ({ signal }) =>
      getData<ByItemResponse>(
        `collections/by-item${queryString({ kind: query?.kind, id: query?.id })}`,
        signal
      ),
    enabled: Boolean(query?.id) && (options.enabled ?? true),
    staleTime: 30 * 1000,
  });
}

function assertBatch(size: number): void {
  if (size > MAX_ITEMS_PER_CALL) {
    throw new RangeError(`at most ${MAX_ITEMS_PER_CALL} items per call, got ${size}`);
  }
}

/**
 * Refresh everything an item write can change: items, counts, cover, by-item lookups.
 *
 * The cached counts move by `delta` at once (see `countsCache`). The items and by-item lookups
 * refetch now; the records that carry counts and cover refetch after `COUNTS_SETTLE_MS`,
 * because the server's rollup lags the write and an earlier read would undo the update.
 */
function useInvalidateAfterItemWrite() {
  const queryClient = useQueryClient();
  return (collectionId: string, delta = 0) => {
    applyItemCountDelta(queryClient, collectionId, delta);
    setTimeout(() => {
      void queryClient.invalidateQueries({ queryKey: collectionKeys.scope(collectionId) });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.lists() });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.allChildren() });
    }, COUNTS_SETTLE_MS);
    return Promise.all([
      queryClient.invalidateQueries({ queryKey: collectionKeys.items(collectionId) }),
      queryClient.invalidateQueries({ queryKey: collectionKeys.allByItem() }),
    ]);
  };
}

/** Add up to 250 items; each entry is added, skipped or failed on its own. */
export function useAddItems() {
  const invalidate = useInvalidateAfterItemWrite();
  return useMutation<BulkItemsResponse, ApiError, { collectionId: string; data: AddItemsInput }>({
    mutationFn: ({ collectionId, data }) => {
      assertBatch(data.items.length);
      return sendData<BulkItemsResponse>('post', `collections/${collectionId}/items`, data);
    },
    onSuccess: (result, { collectionId }) => invalidate(collectionId, result.summary.added),
  });
}

/** Remove up to 250 items. A rule-fed item becomes excluded and can be restored. */
export function useRemoveItems() {
  const invalidate = useInvalidateAfterItemWrite();
  return useMutation<BulkItemsResponse, ApiError, { collectionId: string; data: RemoveItemsInput }>(
    {
      mutationFn: ({ collectionId, data }) => {
        assertBatch(data.refKeys.length);
        return sendData<BulkItemsResponse>(
          'post',
          `collections/${collectionId}/items/remove`,
          data
        );
      },
      onSuccess: (result, { collectionId }) => invalidate(collectionId, -result.summary.removed),
    }
  );
}

/** Reorder one item between two neighbours, or replace a segment's range. */
export function useMoveItem() {
  const queryClient = useQueryClient();
  return useMutation<
    SingleItemResponse,
    ApiError,
    { collectionId: string; refKey: string; data: MoveItemInput }
  >({
    mutationFn: ({ collectionId, refKey, data }) =>
      sendData<SingleItemResponse>(
        'patch',
        `collections/${collectionId}/items/${encodeRefKey(refKey)}`,
        data
      ),
    onSuccess: (_result, { collectionId }) =>
      queryClient.invalidateQueries({ queryKey: collectionKeys.items(collectionId) }),
  });
}

/** Clear an exclusion so a rule-matched item comes back. */
export function useRestoreItem() {
  const invalidate = useInvalidateAfterItemWrite();
  return useMutation<SingleItemResponse, ApiError, { collectionId: string; refKey: string }>({
    mutationFn: ({ collectionId, refKey }) =>
      sendData<SingleItemResponse>(
        'post',
        `collections/${collectionId}/items/${encodeRefKey(refKey)}/restore`
      ),
    onSuccess: (_result, { collectionId }) => invalidate(collectionId),
  });
}
