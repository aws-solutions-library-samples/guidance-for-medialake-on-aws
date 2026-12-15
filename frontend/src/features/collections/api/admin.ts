/** Orphaned collections (tenant admin): list the tenant-owned ones and reassign them. */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { ApiError } from '@/shared/api';
import { useCursorInfiniteList } from '@/shared/api/useCursorInfiniteList';
import type { Collection, ReassignInput } from '../types';
import { collectionKeys } from './keys';
import { fetchPage, sendData } from './http';
import { invalidateCollectionListViews, setCollectionData } from './collections';

export function useOrphanedCollections(options: { limit?: number; enabled?: boolean } = {}) {
  const limit = options.limit ?? 50;
  return useCursorInfiniteList<Collection>({
    queryKey: collectionKeys.orphaned(),
    fetchPage: (cursor) => fetchPage<Collection>('collections/orphaned', { limit }, cursor),
    enabled: options.enabled,
    staleTime: 30 * 1000,
  });
}

/** Give an orphaned collection to a user or a team. */
export function useReassignCollection() {
  const queryClient = useQueryClient();
  return useMutation<Collection, ApiError, { collectionId: string; data: ReassignInput }>({
    mutationFn: ({ collectionId, data }) =>
      sendData<Collection>('post', `collections/${collectionId}/reassign`, data),
    onSuccess: async (collection) => {
      setCollectionData(queryClient, collection.id, collection);
      await invalidateCollectionListViews(queryClient);
    },
  });
}
