/** Cover hooks: set a slot from an asset, an upload or automatic; reset; credits. */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { ApiError } from '@/shared/api';
import type {
  Collection,
  CoverCredit,
  CoverCreditsResponse,
  CoverSlot,
  SetCoverInput,
} from '../types';
import { collectionKeys } from './keys';
import { getData, sendData } from './http';
import { invalidateCollectionListViews, setCollectionData } from './collections';

export function useSetCover() {
  const queryClient = useQueryClient();
  return useMutation<
    Collection,
    ApiError,
    { collectionId: string; slot: CoverSlot; data: SetCoverInput }
  >({
    mutationFn: ({ collectionId, slot, data }) =>
      sendData<Collection>('put', `collections/${collectionId}/cover/${slot}`, data),
    onSuccess: async (collection, { collectionId }) => {
      setCollectionData(queryClient, collection.id, collection);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: collectionKeys.coverCredits(collectionId) }),
        invalidateCollectionListViews(queryClient),
      ]);
    },
  });
}

/** Reset a slot to automatic. */
export function useResetCover() {
  const queryClient = useQueryClient();
  return useMutation<Collection, ApiError, { collectionId: string; slot: CoverSlot }>({
    mutationFn: ({ collectionId, slot }) =>
      sendData<Collection>('delete', `collections/${collectionId}/cover/${slot}`),
    onSuccess: async (collection, { collectionId }) => {
      setCollectionData(queryClient, collection.id, collection);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: collectionKeys.coverCredits(collectionId) }),
        invalidateCollectionListViews(queryClient),
      ]);
    },
  });
}

/** Credits for upload covers and the assets that cover references. */
export function useCoverCredits(collectionId: string | null | undefined) {
  return useQuery<CoverCredit[], ApiError>({
    queryKey: collectionKeys.coverCredits(collectionId ?? ''),
    queryFn: async ({ signal }) =>
      (await getData<CoverCreditsResponse>(`collections/${collectionId}/cover/credits`, signal))
        .credits,
    enabled: Boolean(collectionId),
    staleTime: 60 * 1000,
  });
}
