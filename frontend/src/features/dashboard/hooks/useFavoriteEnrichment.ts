/**
 * useFavoriteEnrichment — client-side display enrichment for favorites.
 *
 * The `/me/favorites` API returns bare references (itemId + itemType) without
 * display metadata (no name, no thumbnail). This hook enriches favorites
 * through the owning resource APIs so widgets can render human-readable
 * labels and real thumbnails:
 *
 * - `asset`       → `GET assets/{id}`       (title + thumbnailPath + assetType,
 *                                            via `transformApiAsset`)
 * - `collection`  → `GET collections/{id}`  (name + coverImage)
 * - other types   → no lookup; callers keep an honest type-icon placeholder
 *
 * Lookups use dashboard-scoped query keys (NOT the resource detail keys — the
 * cached shape here is a small display projection, not the full entity, so
 * sharing keys would corrupt the detail caches). Individual lookup failures
 * are tolerated: the favorite simply stays un-enriched.
 */

import { useQueries } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import type { ApiResponse } from '@/shared/api/types';
import type { Favorite } from '@/features/me/types/me.types';
import {
  transformApiAsset,
  type BackendAssetResponse,
} from '@/features/assets/utils/transformAsset';
import type { AssetType } from '@/features/asset-detail/types';

/** Display metadata resolved for a single favorited item. */
export interface FavoriteDisplayInfo {
  displayName?: string;
  thumbnailUrl?: string;
  /** Media type, so a card can pick the same renderer the asset grids use. */
  assetType?: AssetType;
}

/**
 * The subset of `GET collections/{id}` this module reads.
 *
 * Assets go through `transformApiAsset` (the same transform the asset-detail
 * read uses) rather than being hand-read here: `GET assets/{id}` returns the
 * display name as `title`, its thumbnail as an unsigned `thumbnailPath`, and
 * its media type as `assetType` — reading `.name`/`.thumbnailUrl` off the raw
 * payload silently produced `undefined` on all three, which is why favorites
 * rendered as "Untitled Asset" with a generic file icon and execution rows fell
 * back to raw asset ids. Collections have no such transform, so their two
 * fields are still read directly.
 */
interface RawCollectionPayload {
  name?: string;
  title?: string;
  coverImage?: string;
}

interface EnrichmentEntry extends FavoriteDisplayInfo {
  itemId: string;
}

/** Resolve one asset's display info through the canonical asset transform. */
async function fetchAssetDisplayInfo(
  itemId: string,
  options: { suppressGlobalError?: boolean } = {}
): Promise<EnrichmentEntry> {
  const response = await api.get<ApiResponse<BackendAssetResponse>>(`assets/${itemId}`, options);
  const asset = transformApiAsset(response.data);
  return {
    itemId,
    displayName: asset.name,
    thumbnailUrl: asset.thumbnailUrl,
    assetType: asset.type,
  };
}

const STALE_TIME = 5 * 60 * 1000; // matches the resource detail hooks

/**
 * Resolve display info (name + thumbnail) for a list of asset IDs.
 *
 * Shares query keys (and therefore cache) with the favorites enrichment
 * above, so an asset enriched for one widget is free for the other. Failed
 * lookups are tolerated — the asset simply stays un-enriched. Lookups that
 * fail because the asset cannot be opened are additionally surfaced:
 * ``notFoundIds`` (confirmed 404 — safe to prune server-side) and
 * ``unavailableIds`` (404 or 403 — hide from display; the fail-closed edge
 * authorizer reports deleted assets as 403).
 */
export function useAssetDisplayEnrichment(assetIds: string[]) {
  const uniqueIds = [...new Set(assetIds)];

  return useQueries({
    queries: uniqueIds.map((itemId) => ({
      queryKey: ['dashboard', 'favorite-enrichment', 'asset', itemId] as const,
      queryFn: () => fetchAssetDisplayInfo(itemId, { suppressGlobalError: true }),
      staleTime: STALE_TIME,
      retry: false,
    })),
    combine: (results) => {
      const byItemId = new Map<string, FavoriteDisplayInfo>();
      const notFoundIds = new Set<string>();
      const unavailableIds = new Set<string>();
      results.forEach((result, index) => {
        if (result.data) {
          byItemId.set(result.data.itemId, {
            displayName: result.data.displayName,
            thumbnailUrl: result.data.thumbnailUrl,
            assetType: result.data.assetType,
          });
          return;
        }
        if (!ApiError.isApiError(result.error)) return;
        // 404 — the asset is confirmed gone. 403 — the fail-closed edge
        // authorizer denies unresolvable OR unauthorized resources before the
        // handler, so a deleted asset also surfaces as 403; either way the
        // caller cannot open it.
        if (result.error.status === 404) {
          notFoundIds.add(uniqueIds[index]);
          unavailableIds.add(uniqueIds[index]);
        } else if (result.error.status === 403) {
          unavailableIds.add(uniqueIds[index]);
        }
      });
      return {
        byItemId,
        notFoundIds,
        unavailableIds,
        isEnriching: results.some((r) => r.isLoading),
      };
    },
  });
}

/**
 * Resolve display info (name + thumbnail) for a list of favorites.
 *
 * Returns `byItemId` — a map keyed by `itemId`. Favorites whose type has no
 * owning-resource lookup (workflow/entity/search) or whose lookup failed are
 * simply absent from the map.
 */
export function useFavoriteEnrichment(favorites: Favorite[]) {
  const assetIds = [
    ...new Set(favorites.filter((f) => f.itemType === 'asset').map((f) => f.itemId)),
  ];
  const collectionIds = [
    ...new Set(favorites.filter((f) => f.itemType === 'collection').map((f) => f.itemId)),
  ];

  return useQueries({
    queries: [
      ...assetIds.map((itemId) => ({
        queryKey: ['dashboard', 'favorite-enrichment', 'asset', itemId] as const,
        queryFn: () => fetchAssetDisplayInfo(itemId),
        staleTime: STALE_TIME,
        retry: false,
      })),
      ...collectionIds.map((itemId) => ({
        queryKey: ['dashboard', 'favorite-enrichment', 'collection', itemId] as const,
        queryFn: async (): Promise<EnrichmentEntry> => {
          const response = await api.get<ApiResponse<RawCollectionPayload>>(
            `collections/${itemId}`
          );
          return {
            itemId,
            displayName: response.data.name ?? response.data.title,
            thumbnailUrl: response.data.coverImage,
          };
        },
        staleTime: STALE_TIME,
        retry: false,
      })),
    ],
    combine: (results) => {
      const byItemId = new Map<string, FavoriteDisplayInfo>();
      for (const result of results) {
        if (!result.data) continue;
        byItemId.set(result.data.itemId, {
          displayName: result.data.displayName,
          thumbnailUrl: result.data.thumbnailUrl,
          assetType: result.data.assetType,
        });
      }
      return {
        byItemId,
        isEnriching: results.some((r) => r.isLoading),
      };
    },
  });
}
