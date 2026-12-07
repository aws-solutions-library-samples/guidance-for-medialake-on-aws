/**
 * Me Service API Hooks
 *
 * React Query hooks for the Me Service endpoints using flexible query factories.
 *
 * **Migration Notes:**
 * - Profile/Settings/Stats/Account: Singleton resources, using manual hooks
 * - Favorites: Resource with IDs, using createResourceHooks factory
 *
 * **Architecture:**
 * Singleton resources (/me, /me/settings) don't map well to the standard
 * CRUD factory pattern which expects paths like `/resource/{id}`. We keep manual
 * implementations for these but follow factory conventions.
 */

import {
  useQuery,
  useMutation,
  useQueryClient,
  useInfiniteQuery,
  type UseQueryOptions,
  type InfiniteData,
  type QueryClient,
} from '@tanstack/react-query';
import {
  api,
  ApiError,
  meKeys,
  favoriteKeys,
  recentAssetKeys,
  insertEntityIntoLists,
  restoreLists,
  scheduleListReconcile,
  snapshotLists,
  transformListCache,
} from '@/shared/api';
import type { ApiResponse, ApiListResponse, OptimisticContext } from '@/shared/api/types';
import type {
  MeProfile,
  MeSettings,
  MeAccount,
  UpdateProfileRequest,
  UpdateSettingsRequest,
  ProfileUpdateResponse,
  Favorite,
  CreateFavoriteRequest,
  RecentAsset,
  RecordRecentAssetRequest,
} from '../types/me.types';
import { logger } from '@/utils/logger';

// Profile Hooks (Singleton Resource)

/**
 * Fetch the current user's profile.
 * Singleton resource at /me.
 */
export function useProfile(
  options?: Omit<UseQueryOptions<MeProfile, ApiError>, 'queryKey' | 'queryFn'>
) {
  return useQuery<MeProfile, ApiError>({
    queryKey: meKeys.detail('profile'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<MeProfile>>('me');
      return response.data;
    },
    staleTime: 5 * 60 * 1000, // 5 minutes
    ...options,
  });
}

/**
 * Update the current user's profile.
 */
export function useUpdateProfile() {
  const queryClient = useQueryClient();

  return useMutation<ProfileUpdateResponse, ApiError, UpdateProfileRequest>({
    mutationFn: async (data) => {
      const response = await api.patch<ApiResponse<ProfileUpdateResponse>>('me', data);
      return response.data;
    },
    onSuccess: (updated) => {
      // Update the profile cache with the new display name
      queryClient.setQueryData<MeProfile>(meKeys.detail('profile'), (old) => {
        if (!old) return old;
        return {
          ...old,
          displayName: updated.displayName,
          updatedAt: updated.updatedAt,
        };
      });
      logger.info('[Me] Profile updated', { displayName: updated.displayName });
    },
    onError: (error) => {
      logger.error('[Me] Profile update failed', {
        code: error.code,
        message: error.message,
      });
    },
  });
}

// Settings Hooks (Singleton Resource)

/**
 * Fetch the current user's settings.
 * Singleton resource at /me/settings.
 */
export function useSettings(
  options?: Omit<UseQueryOptions<MeSettings, ApiError>, 'queryKey' | 'queryFn'>
) {
  return useQuery<MeSettings, ApiError>({
    queryKey: meKeys.detail('settings'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<MeSettings>>('me/settings');
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
    ...options,
  });
}

/**
 * Update user settings with partial merge.
 */
export function useUpdateSettings() {
  const queryClient = useQueryClient();

  return useMutation<MeSettings, ApiError, UpdateSettingsRequest>({
    mutationFn: async (data) => {
      const response = await api.patch<ApiResponse<MeSettings>>('me/settings', data);
      return response.data;
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(meKeys.detail('settings'), updated);
      logger.info('[Me] Settings updated');
    },
    onError: (error) => {
      logger.error('[Me] Settings update failed', {
        code: error.code,
        message: error.message,
      });
    },
  });
}

// Favorites Hooks (Manual Implementation)

/**
 * Favorites cannot use createResourceHooks factory because:
 * - Favorite type doesn't extend BaseEntity (has favoriteId, not id)
 * - Uses composite key structure (itemType + itemId) in URL
 * - DELETE endpoint is /me/favorites/{itemType}/{itemId}, not /me/favorites/{id}
 *
 * We keep the manual implementation but follow factory conventions.
 */

/**
 * Fetch the first page of the user's favorites (newest first), for showing a list.
 *
 * Not for deciding whether an item is a favorite: that needs `useFavoriteStatus`,
 * which asks about the items on screen. This page holds only the newest 50.
 */
export function useFavorites(
  filters?: { itemType?: string },
  options?: Omit<UseQueryOptions<Favorite[], ApiError>, 'queryKey' | 'queryFn'>
) {
  return useQuery<Favorite[], ApiError>({
    queryKey: favoriteKeys.list(filters ?? {}),
    queryFn: async () => {
      const params = new URLSearchParams();
      if (filters?.itemType) params.set('itemType', filters.itemType);
      const url = params.toString() ? `me/favorites?${params}` : 'me/favorites';
      const response = await api.get<ApiListResponse<Favorite>>(url);
      return response.data.items;
    },
    staleTime: 2 * 60 * 1000, // 2 minutes
    ...options,
  });
}

/**
 * Fetch favorites with infinite scroll pagination.
 */
export function useInfiniteFavorites(
  filters?: { itemType?: string },
  options?: { pageSize?: number }
) {
  const pageSize = options?.pageSize ?? 50;

  return useInfiniteQuery<
    ApiListResponse<Favorite>,
    ApiError,
    InfiniteData<ApiListResponse<Favorite>>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: [...favoriteKeys.list(filters ?? {}), 'infinite'] as const,
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams();
      params.set('pageSize', String(pageSize));
      if (pageParam) params.set('cursor', pageParam);
      if (filters?.itemType) params.set('itemType', filters.itemType);
      const response = await api.get<ApiListResponse<Favorite>>(`me/favorites?${params}`);
      return response;
    },
    getNextPageParam: (lastPage) => lastPage.data.pagination.nextCursor ?? undefined,
    initialPageParam: undefined as string | undefined,
    staleTime: 2 * 60 * 1000,
  });
}

/**
 * Add an item to favorites.
 * Custom implementation (Favorite doesn't extend BaseEntity and the composite
 * key/URL don't fit the CRUD factory), but follows the same read-your-writes
 * pattern: optimistically insert the authoritative favorite into the cached
 * lists, then reconcile after the projection SLA.
 */
export function useAddFavorite() {
  const queryClient = useQueryClient();

  return useMutation<Favorite, ApiError, CreateFavoriteRequest>({
    mutationFn: async (data) => {
      const response = await api.post<ApiResponse<Favorite>>('me/favorites', data);
      return response.data;
    },
    onSuccess: async (newFavorite) => {
      // Insert the new favorite into every cached favorites list (flat +
      // infinite) so it shows immediately; views filtered to a different
      // itemType are skipped by the default filter matcher.
      await queryClient.cancelQueries({ queryKey: favoriteKeys.lists() });
      insertEntityIntoLists<Favorite>(queryClient, favoriteKeys.lists(), newFavorite, {
        keyField: 'favoriteId',
      });
      scheduleListReconcile(queryClient, favoriteKeys.lists());
      logger.info('[Me] Favorite added', {
        itemId: newFavorite.itemId,
        itemType: newFavorite.itemType,
      });
    },
    onError: (error) => {
      logger.error('[Me] Add favorite failed', {
        code: error.code,
        message: error.message,
      });
    },
  });
}

/**
 * Remove an item from favorites.
 * Custom implementation due to the composite key in the URL path
 * (`DELETE /me/favorites/{itemType}/{itemId}`). Optimistically removes the row
 * from ALL cached list shapes (flat array, infinite, single-page) by the
 * composite `itemType`+`itemId` key, with rollback on failure and a delayed
 * reconcile so the removed row does not reappear from the lagging read store.
 */
export function useRemoveFavorite() {
  const queryClient = useQueryClient();

  return useMutation<
    void,
    ApiError,
    { itemType: string; itemId: string },
    OptimisticContext<Favorite>
  >({
    mutationFn: async ({ itemType, itemId }) => {
      await api.delete(`me/favorites/${itemType}/${itemId}`);
    },
    onMutate: async ({ itemType, itemId }) => {
      await queryClient.cancelQueries({ queryKey: favoriteKeys.lists() });
      const previousLists = snapshotLists(queryClient, favoriteKeys.lists());
      queryClient.setQueriesData({ queryKey: favoriteKeys.lists() }, (old: unknown) =>
        transformListCache<Favorite>(old, (items) =>
          items.filter((f) => !(f.itemType === itemType && f.itemId === itemId))
        )
      );
      return { previousLists };
    },
    onError: (error, _variables, context) => {
      restoreLists(queryClient, context?.previousLists);
      logger.error('[Me] Remove favorite failed', {
        code: error.code,
        message: error.message,
      });
    },
    onSuccess: (_data, { itemType, itemId }) => {
      scheduleListReconcile(queryClient, favoriteKeys.lists());
      logger.info('[Me] Favorite removed', { itemType, itemId });
    },
  });
}

// Recent Assets Hooks

/**
 * Fetch the user's recently touched assets (newest first, server-capped).
 */
export function useMyRecentAssets(
  options?: Omit<UseQueryOptions<RecentAsset[], ApiError>, 'queryKey' | 'queryFn'> & {
    pageSize?: number;
  }
) {
  const { pageSize, ...queryOptions } = options ?? {};
  return useQuery<RecentAsset[], ApiError>({
    queryKey: recentAssetKeys.list({ pageSize: pageSize ?? 20 }),
    queryFn: async () => {
      const params = new URLSearchParams();
      if (pageSize) params.set('pageSize', String(pageSize));
      const url = params.toString() ? `me/recent-assets?${params}` : 'me/recent-assets';
      const response = await api.get<ApiListResponse<RecentAsset>>(url);
      return response.data.items;
    },
    staleTime: 60 * 1000, // 1 minute — refreshes as the user moves around
    ...queryOptions,
  });
}

/**
 * Record an asset touch (view/edit) for the recent-assets list.
 *
 * Fire-and-forget: tracking must never disturb the page that fires it, so
 * failures are logged at debug level and swallowed (no global error toast —
 * the api client is asked to suppress it).
 */
export function useRecordAssetTouch() {
  const queryClient = useQueryClient();

  return useMutation<void, ApiError, RecordRecentAssetRequest>({
    mutationFn: async (data) => {
      await api.post('me/recent-assets', data, { suppressGlobalError: true });
    },
    onSuccess: (_data, variables) => {
      void queryClient.invalidateQueries({ queryKey: recentAssetKeys.lists() });
      logger.debug('[Me] Asset touch recorded', { assetId: variables.assetId });
    },
    onError: (error, variables) => {
      logger.debug('[Me] Asset touch recording failed (ignored)', {
        assetId: variables.assetId,
        code: error.code,
      });
    },
  });
}

/**
 * Clear the user's entire recent-assets view history (privacy).
 */
export function useClearRecentAssets() {
  const queryClient = useQueryClient();

  return useMutation<void, ApiError, void>({
    mutationFn: async () => {
      await api.delete('me/recent-assets');
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: recentAssetKeys.lists() });
      logger.info('[Me] Recent assets cleared');
    },
    onError: (error) => {
      logger.error('[Me] Clear recent assets failed', {
        code: error.code,
        message: error.message,
      });
    },
  });
}

/**
 * Remove a single recent-asset record.
 *
 * Fire-and-forget prune used when the underlying asset no longer exists
 * (enrichment 404). The endpoint is idempotent (204 either way); failures
 * are swallowed so a prune can never disturb the widget.
 */
export function useRemoveRecentAsset() {
  const queryClient = useQueryClient();

  return useMutation<void, ApiError, { assetId: string }>({
    mutationFn: async ({ assetId }) => {
      await api.delete(`me/recent-assets/${encodeURIComponent(assetId)}`, {
        suppressGlobalError: true,
      });
    },
    onSuccess: (_data, { assetId }) => {
      void queryClient.invalidateQueries({ queryKey: recentAssetKeys.lists() });
      logger.debug('[Me] Recent asset pruned', { assetId });
    },
    onError: (error, { assetId }) => {
      logger.debug('[Me] Recent asset prune failed (ignored)', { assetId, code: error.code });
    },
  });
}

// Account Hooks (Singleton Resource + Actions)

/**
 * Fetch account security overview.
 * Singleton resource at /me/account.
 */
export function useAccount(
  options?: Omit<UseQueryOptions<MeAccount, ApiError>, 'queryKey' | 'queryFn'>
) {
  return useQuery<MeAccount, ApiError>({
    queryKey: meKeys.detail('account'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<MeAccount>>('me/account');
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
    ...options,
  });
}

// Utility Functions

/**
 * Invalidate all Me-related queries.
 */
export async function invalidateMe(queryClient: QueryClient) {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: meKeys.all }),
    queryClient.invalidateQueries({ queryKey: favoriteKeys.all }),
  ]);
}

/**
 * Prefetch profile data.
 */
export async function prefetchProfile(queryClient: QueryClient) {
  await queryClient.prefetchQuery({
    queryKey: meKeys.detail('profile'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<MeProfile>>('me');
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
  });
}
