/**
 * Which of the items on screen the user has favorited.
 *
 * Cards used to read the first page of `GET me/favorites` (50 rows) and treat
 * anything missing as "not a favorite", so every heart was wrong once a user had
 * more than 50 favorites of a type. This asks the server about the items being
 * shown instead (`GET me/favorites?itemType=&itemIds=`, at most 100 per request),
 * so the answer is right however many favorites the user has.
 *
 * Ids are chunked in the order they arrive, so when an infinite list grows only
 * the last chunk's request changes; earlier chunks stay cached.
 *
 * The answer arrives one request after the items do. Until an item's chunk has
 * answered, ``isKnown(id)`` is false and cards disable the heart: an empty heart
 * pressed in that window would try to add a favorite that may already exist.
 * Until then each chunk's placeholder is built from favorites already in the
 * cache (earlier lookups, the favorites list), so known favorites show at once
 * and keep their hearts while a grown chunk reloads. The lookups live
 * under `favoriteKeys.lists()`, so the existing add/remove mutations update them
 * optimistically and reconcile them like every other favorites list.
 */

import {
  useQueries,
  useQueryClient,
  type QueryClient,
  type UseQueryResult,
} from '@tanstack/react-query';
import { useCallback, useMemo } from 'react';
import { api, favoriteKeys } from '@/shared/api';
import type { ApiListResponse } from '@/shared/api/types';
import type { Favorite } from '../types/me.types';

/** Server limit on item ids per lookup. */
export const FAVORITE_LOOKUP_CHUNK = 100;

export interface FavoriteStatus {
  /** True when the item is a favorite (false while unknown). */
  isFavorite: (itemId: string) => boolean;
  /** Every favorited id among those asked about. */
  favoriteIds: ReadonlySet<string>;
  /** True once the server has answered for this item. */
  isKnown: (itemId: string) => boolean;
  /** True until every chunk has answered at least once. */
  isLoading: boolean;
}

/**
 * Longest encoded ``itemIds`` value one lookup sends. The CloudFront WAF refuses a
 * long query string with a 403 (50 entity ids, about 2.2 KB encoded, were refused on
 * a test deployment), so a chunk is bounded by size as well as by the server's count limit.
 */
export const FAVORITE_LOOKUP_MAX_CHARS = 1500;

export function chunkIds(
  itemIds: readonly string[],
  size = FAVORITE_LOOKUP_CHUNK,
  maxChars = FAVORITE_LOOKUP_MAX_CHARS
): string[][] {
  const unique = [...new Set(itemIds.filter(Boolean))];
  const chunks: string[][] = [];
  let current: string[] = [];
  let chars = 0;
  for (const id of unique) {
    // Each id is sent URL-encoded and joined with an encoded comma (3 chars).
    const cost = encodeURIComponent(id).length + (current.length ? 3 : 0);
    if (current.length && (current.length >= size || chars + cost > maxChars)) {
      chunks.push(current);
      current = [];
      chars = 0;
    }
    current.push(id);
    chars += current.length === 1 ? encodeURIComponent(id).length : cost;
  }
  if (current.length) chunks.push(current);
  return chunks;
}

/** Favorites of ``itemType`` among ``ids`` that any cached favorites list holds. */
export function cachedFavorites(
  queryClient: QueryClient,
  itemType: string,
  ids: readonly string[]
): Favorite[] {
  const wanted = new Set(ids);
  const found = new Map<string, Favorite>();
  for (const [, data] of queryClient.getQueriesData({ queryKey: favoriteKeys.lists() })) {
    const pages = (data as { pages?: { data?: { items?: Favorite[] } }[] } | undefined)?.pages;
    const lists: unknown[] = pages ? pages.map((page) => page?.data?.items) : [data];
    for (const list of lists) {
      if (!Array.isArray(list)) continue;
      for (const favorite of list as Favorite[]) {
        if (favorite?.itemType === itemType && wanted.has(favorite.itemId)) {
          found.set(favorite.itemId, favorite);
        }
      }
    }
  }
  return [...found.values()];
}

export function useFavoriteStatus(itemType: string, itemIds: readonly string[]): FavoriteStatus {
  // Recompute chunks only when the ids actually change, not on every new array.
  const queryClient = useQueryClient();
  const idsKey = itemIds.join('\u0000');
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const chunks = useMemo(() => chunkIds(itemIds), [idsKey]);

  // `combine` is re-run only when a query's result changes, so the set keeps its
  // identity across renders and card action factories do not churn.
  const combine = useCallback(
    (results: UseQueryResult<Favorite[]>[]) => {
      const ids = new Set<string>();
      const known = new Set<string>();
      results.forEach((result, index) => {
        for (const favorite of result.data ?? []) {
          if (favorite.itemType !== itemType) continue;
          ids.add(favorite.itemId);
          // A favorite carried over from the previous answer is still a fact.
          known.add(favorite.itemId);
        }
        if (result.isSuccess && !result.isPlaceholderData) {
          for (const id of chunks[index] ?? []) known.add(id);
        }
      });
      return {
        favoriteIds: ids as ReadonlySet<string>,
        knownIds: known as ReadonlySet<string>,
        // A placeholder (cached favorites) is not the server's answer yet.
        isLoading: results.some((r) => r.isPending || r.isPlaceholderData),
      };
    },
    [itemType, chunks]
  );

  const { favoriteIds, knownIds, isLoading } = useQueries({
    queries: chunks.map((chunk) => ({
      queryKey: favoriteKeys.list({ itemType, itemIds: chunk }),
      queryFn: async () => {
        const params = new URLSearchParams({ itemType, itemIds: chunk.join(',') });
        const response = await api.get<ApiListResponse<Favorite>>(`me/favorites?${params}`);
        return response.data.items;
      },
      staleTime: 2 * 60 * 1000,
      // Favorites already known from the cache, while this chunk answers.
      placeholderData: () => cachedFavorites(queryClient, itemType, chunk),
    })),
    combine,
  });

  const isFavorite = useCallback((itemId: string) => favoriteIds.has(itemId), [favoriteIds]);
  const isKnown = useCallback((itemId: string) => knownIds.has(itemId), [knownIds]);
  return { isFavorite, favoriteIds, isKnown, isLoading };
}
