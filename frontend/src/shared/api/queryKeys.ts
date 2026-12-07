/**
 * Query Key Factory
 *
 * Centralized query key generation for React Query following
 * hierarchical patterns for efficient cache invalidation.
 *
 * @example
 * ```ts
 * // Create keys for a resource
 * const assetKeys = createQueryKeys<AssetFilters>('assets');
 *
 * // Use in queries
 * useQuery({ queryKey: assetKeys.list({ status: 'active' }), ... });
 *
 * // Invalidate all lists
 * queryClient.invalidateQueries({ queryKey: assetKeys.lists() });
 *
 * // Invalidate specific detail
 * queryClient.invalidateQueries({ queryKey: assetKeys.detail(id) });
 * ```
 */

import type { QueryKeyFactory } from './types';

// Query Key Factory

/**
 * Creates a typed query key factory for a resource.
 *
 * Generates hierarchical keys that enable:
 * - Fine-grained cache invalidation
 * - Automatic query matching
 * - Type-safe filter parameters
 *
 * @param resource - Resource name (e.g., 'assets', 'collections')
 * @returns Query key factory with methods for all, lists, list, details, detail, custom
 */
export function createQueryKeys<TFilters = Record<string, unknown>>(
  resource: string
): QueryKeyFactory<TFilters> {
  const all = [resource] as const;

  return {
    /** Root key for all queries of this resource */
    all,

    /** Key for all list queries */
    lists: () => [...all, 'list'] as const,

    /** Key for a specific filtered list */
    list: (filters: TFilters) => [...all, 'list', filters] as const,

    /** Key for all detail queries */
    details: () => [...all, 'detail'] as const,

    /** Key for a specific entity detail */
    detail: (id: string) => [...all, 'detail', id] as const,

    /** Key for custom sub-queries (e.g., nested resources) */
    custom: (...parts: string[]) => [...all, ...parts] as const,
  };
}

// Pre-built Key Factories for Shared Resources
//
// A resource's query keys are owned by that resource's feature module (the
// single source of truth), e.g. `assetQueryKeys` in `features/assets/api`,
// `connectorKeys` in `features/connectors/api`, `tenantKeys` in
// `features/tenants/api`. Only the "me" service keys live here, because they
// are consumed by more than one feature (the `me` feature and `config`'s
// tenant-switch hooks both address `/me/*`).

/** Filters for the favorites list (`/me/favorites`). */
export interface FavoriteFilters {
  itemType?: string;
  /** A favorite-status lookup for exactly these items (`useFavoriteStatus`). */
  itemIds?: readonly string[];
}

/** Query keys for the Me service (`/me`, `/me/settings`, `/me/tenants`, ...). */
export const meKeys = createQueryKeys<Record<string, unknown>>('me');

/** Query keys for the current user's favorites (`/me/favorites`). */
export const favoriteKeys = createQueryKeys<FavoriteFilters>('me-favorites');

/** Query keys for the current user's recently touched assets (`/me/recent-assets`). */
export const recentAssetKeys = createQueryKeys<Record<string, unknown>>('me-recent-assets');

/** Query keys for the current user's search history (`/me/search/history`). */
export const searchHistoryKeys = createQueryKeys<Record<string, unknown>>('me-search-history');

/** Query keys for the current user's saved searches (`/me/saved-searches`). */
export const savedSearchKeys = createQueryKeys<Record<string, unknown>>('me-saved-searches');

// Utility Functions

/**
 * Check if a query key matches a pattern.
 * Useful for selective cache invalidation.
 *
 * @param queryKey - The query key to check
 * @param pattern - The pattern to match against
 * @returns True if the query key starts with the pattern
 */
export function matchesQueryKey(
  queryKey: readonly unknown[],
  pattern: readonly unknown[]
): boolean {
  if (queryKey.length < pattern.length) return false;

  return pattern.every((part, index) => {
    const keyPart = queryKey[index];
    if (typeof part === 'object' && typeof keyPart === 'object') {
      return JSON.stringify(part) === JSON.stringify(keyPart);
    }
    return part === keyPart;
  });
}

/**
 * Create a predicate function for query filtering.
 *
 * @param pattern - The pattern to match
 * @returns Predicate function for use with queryClient.invalidateQueries
 *
 * @example
 * ```ts
 * queryClient.invalidateQueries({
 *   predicate: createQueryPredicate(assetKeys.lists())
 * });
 * ```
 */
export function createQueryPredicate(pattern: readonly unknown[]) {
  return (query: { queryKey: readonly unknown[] }) => matchesQueryKey(query.queryKey, pattern);
}
