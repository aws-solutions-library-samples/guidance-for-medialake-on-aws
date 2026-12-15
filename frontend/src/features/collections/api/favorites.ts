/** Favorite hooks. A favorite is private to its user and has no cap. */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { ApiError } from '@/shared/api';
import { useCursorPages } from '@/shared/api/useCursorPages';
import type { Collection, FavoriteResult } from '../types';
import { collectionKeys } from './keys';
import { sendData } from './http';

/** Every favorite, walked to the end (bounded by `useCursorPages`). */
export function useFavoriteCollections(options: { enabled?: boolean } = {}) {
  return useCursorPages<Collection>({
    queryKey: collectionKeys.favorites(),
    path: 'collections/favorites',
    enabled: options.enabled,
  });
}

/** The ids of the caller's favorites, for cards that need an `isFavorite` flag. */
export function useFavoriteCollectionIds(options: { enabled?: boolean } = {}): Set<string> {
  const { rows } = useFavoriteCollections(options);
  return new Set(rows.map((c) => c.id));
}

export function useSetCollectionFavorite() {
  const queryClient = useQueryClient();
  return useMutation<FavoriteResult, ApiError, { collectionId: string; favorite: boolean }>({
    mutationFn: ({ collectionId, favorite }) =>
      sendData<FavoriteResult>(favorite ? 'put' : 'delete', `collections/${collectionId}/favorite`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: collectionKeys.favorites() }),
  });
}
