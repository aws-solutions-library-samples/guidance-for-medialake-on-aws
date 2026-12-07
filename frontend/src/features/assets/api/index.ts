/**
 * Assets API Hooks
 *
 * React Query hooks for asset CRUD operations.
 * Uses the unified API client and resource hooks factory.
 */

import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { searchKeys } from '@/features/search/api';
import {
  createResourceHooks,
  createQueryKeys,
  createFlexibleActionMutation,
  api,
  ApiError,
  DEFAULT_INFINITE_PAGE_SIZE,
  type ApiResponse,
  type ApiItemsResponse,
  type BaseEntity,
} from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  Asset,
  AssetFilters,
  CreateAssetInput,
  UpdateAssetInput,
  AssetVersion,
  AssetShareLink,
  CreateShareLinkInput,
} from '../types';

// Query Keys

/**
 * Query key factory for assets.
 * Use these keys for cache invalidation and query matching.
 *
 * @example
 * ```ts
 * // Invalidate all asset lists
 * queryClient.invalidateQueries({ queryKey: assetQueryKeys.lists() });
 *
 * // Invalidate specific asset
 * queryClient.invalidateQueries({ queryKey: assetQueryKeys.detail(id) });
 *
 * // Invalidate asset versions
 * queryClient.invalidateQueries({ queryKey: assetQueryKeys.custom('versions', id) });
 * ```
 */
export const assetQueryKeys = createQueryKeys<AssetFilters>('assets');

// Extended Asset Type for API

/**
 * Asset with base entity fields for API compatibility
 */
type AssetEntity = Asset & BaseEntity;

// Resource Hooks

/**
 * Generated CRUD hooks for assets.
 */
const assetHooks = createResourceHooks<
  AssetEntity,
  CreateAssetInput,
  UpdateAssetInput,
  AssetFilters
>({
  name: 'Asset',
  basePath: 'assets',
  keys: assetQueryKeys,
  keyField: 'assetId',
  staleTime: 5 * 60 * 1000, // 5 minutes
  optimisticUpdates: true,
  defaultPageSize: DEFAULT_INFINITE_PAGE_SIZE,
});

// Exported CRUD Hooks

/**
 * Fetch a single asset by ID.
 *
 * @param id - Asset ID (null/undefined disables the query)
 * @param options - Additional React Query options
 *
 * @example
 * ```tsx
 * const { data: asset, isLoading } = useAsset(assetId);
 * ```
 */
export const useAsset = assetHooks.useDetail;

/**
 * Create a new asset.
 *
 * @example
 * ```tsx
 * const createAsset = useCreateAsset();
 *
 * const handleUploadComplete = (uploadResult) => {
 *   createAsset.mutate({
 *     name: 'My Video',
 *     type: 'video',
 *     mimeType: 'video/mp4',
 *     size: uploadResult.size,
 *     sourceKey: uploadResult.key,
 *   });
 * };
 * ```
 */
export const useCreateAsset = assetHooks.useCreate;

/**
 * Remove deleted assets from every cached SEARCH result list (the assets browse page, the
 * search page), and the moments that belong to them.
 *
 * Removed in place rather than invalidated: the search index is updated asynchronously
 * (EventBridge → SQS → indexer), so an immediate refetch would still return the asset and
 * put the card straight back. The live-status channel and the 30s staleTime reconcile later.
 *
 * Exported for tests.
 */
export function removeAssetsFromSearchCaches(
  queryClient: QueryClient,
  assetIds: readonly string[]
): void {
  if (assetIds.length === 0) return;
  const gone = new Set(assetIds);
  queryClient.setQueriesData({ queryKey: searchKeys.all }, (data: unknown) => {
    const infinite = data as { pages?: unknown[] } | undefined;
    if (!infinite || !Array.isArray(infinite.pages)) return data;
    let changed = false;
    const pages = infinite.pages.map((page) => {
      const items = (page as { items?: unknown[] } | null)?.items;
      if (!Array.isArray(items)) return page;
      const kept = items.filter(
        (item) => !gone.has(String((item as { assetId?: unknown } | null)?.assetId ?? ''))
      );
      if (kept.length === items.length) return page;
      changed = true;
      return { ...(page as object), items: kept };
    });
    return changed ? { ...infinite, pages } : data;
  });
}

/**
 * Read an asset's current command revision (`rev`).
 *
 * Every lifecycle command names the revision the caller read. A card or a search hit may
 * carry a stale one, so a command re-reads the asset (the read is `no-store`) right
 * before it sends. Exported for tests.
 */
export async function readAssetRev(assetId: string): Promise<number> {
  const response = await api.get<ApiResponse<{ rev?: number }>>(`assets/${assetId}`);
  return typeof response?.data?.rev === 'number' ? response.data.rev : 0;
}

/** Body every asset lifecycle command takes. */
interface LifecycleCommandBody {
  expectedRev: number;
  reason?: string;
}

async function postLifecycleCommand(
  assetId: string,
  command: 'trash' | 'restore' | 'archive' | 'unarchive',
  body: Omit<LifecycleCommandBody, 'expectedRev'> & { expectedRev?: number } = {}
): Promise<AssetEntity> {
  const expectedRev = body.expectedRev ?? (await readAssetRev(assetId));
  const response = await api.post<ApiResponse<AssetEntity>>(`assets/${assetId}/${command}`, {
    ...body,
    expectedRev,
  });
  return response.data;
}

/**
 * Move ONE asset to trash — `POST /assets/{assetId}/trash` (restorable until purge).
 *
 * Removed from search result lists once the server confirms.
 *
 * @example
 * ```tsx
 * const trashAsset = useDeleteAsset();
 * trashAsset.mutate(assetId);
 * ```
 */
export function useDeleteAsset(options?: {
  onSuccess?: (data: AssetEntity, assetId: string) => void;
  onError?: (error: unknown, assetId: string) => void;
}) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (assetId: string) => postLifecycleCommand(assetId, 'trash'),
    onSuccess: (data, assetId) => {
      removeAssetsFromSearchCaches(queryClient, [assetId]);
      void queryClient.invalidateQueries({ queryKey: assetQueryKeys.detail(assetId) });
      options?.onSuccess?.(data, assetId);
    },
    onError: (error, assetId) => options?.onError?.(error, assetId),
  });
}

// Asset Versions Hooks

/**
 * Fetch versions of an asset.
 *
 * @param assetId - Asset ID
 *
 * @example
 * ```tsx
 * const { data: versions } = useAssetVersions(assetId);
 * ```
 */
export function useAssetVersions(assetId: string | null | undefined) {
  return useQuery({
    queryKey: [...assetQueryKeys.detail(assetId ?? ''), 'versions'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<AssetVersion>>(`assets/${assetId}/versions`);
      return response.data.items;
    },
    enabled: !!assetId,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Restore a previous version of an asset.
 */
export const useRestoreAssetVersion = createFlexibleActionMutation<
  AssetEntity,
  { assetId: string; versionId: string }
>({
  name: 'RestoreAssetVersion',
  basePath: 'assets/{assetId}/versions/{versionId}',
  action: 'restore',
  transformResponse: (response) => (response as ApiResponse<AssetEntity>).data,
  invalidateKeys: (_queryClient, { assetId }) => [
    [...assetQueryKeys.detail(assetId)],
    [...assetQueryKeys.detail(assetId), 'versions'],
  ],
});

// Thumbnail Crop Hooks

/** Master-pixel thumbnail art-direction rect. */
export interface ThumbnailCropRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface ThumbnailCropResponse {
  assetId: string;
  thumbnailCrop: ThumbnailCropRect | null;
  cropRevision: string;
}

/**
 * Set the asset's thumbnail crop rect (master px). The backend stores the
 * presentation attribute and publishes AssetThumbnailCropChanged so the
 * thumbnail-ladder pipeline regenerates under a new crop revision.
 */
export function useSetThumbnailCrop() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: {
      assetId: string;
      rect: ThumbnailCropRect;
    }): Promise<ThumbnailCropResponse> => {
      const response = await api.put<ApiResponse<ThumbnailCropResponse>>(
        `assets/${input.assetId}/thumbnail-crop`,
        input.rect
      );
      return response.data;
    },
    onSuccess: (_data, { assetId }) => {
      queryClient.invalidateQueries({ queryKey: assetQueryKeys.detail(assetId) });
    },
    onError: (error) => {
      logger.error('[Assets] Failed to set thumbnail crop', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
    },
  });
}

/** Clear the thumbnail crop — the ladder regenerates uncropped ('auto'). */
export function useClearThumbnailCrop() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (assetId: string): Promise<ThumbnailCropResponse> => {
      const response = await api.delete<ApiResponse<ThumbnailCropResponse>>(
        `assets/${assetId}/thumbnail-crop`
      );
      return response.data;
    },
    onSuccess: (_data, assetId) => {
      queryClient.invalidateQueries({ queryKey: assetQueryKeys.detail(assetId) });
    },
    onError: (error) => {
      logger.error('[Assets] Failed to clear thumbnail crop', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
    },
  });
}

// Asset Sharing Hooks

/**
 * Fetch share links for an asset.
 */
export function useAssetShareLinks(assetId: string | null | undefined) {
  return useQuery({
    queryKey: [...assetQueryKeys.detail(assetId ?? ''), 'share-links'],
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<AssetShareLink>>(
        `assets/${assetId}/share-links`
      );
      return response.data.items;
    },
    enabled: !!assetId,
    staleTime: 60 * 1000, // 1 minute
  });
}

/**
 * Create a share link for an asset.
 */
export function useCreateShareLink() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ assetId, ...body }: CreateShareLinkInput): Promise<AssetShareLink> => {
      // The asset rides the path; the body is the link's settings and subject only.
      const response = await api.post<ApiResponse<AssetShareLink>>(
        `assets/${encodeURIComponent(assetId)}/share-links`,
        body
      );
      return response.data;
    },
    onSuccess: (_data, { assetId }) => {
      queryClient.invalidateQueries({
        queryKey: [...assetQueryKeys.detail(assetId), 'share-links'],
      });
    },
    onError: (error) => {
      logger.error('[Assets] Failed to create share link', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
    },
  });
}

/**
 * Revoke a share link.
 */
export function useRevokeShareLink() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ assetId, linkId }: { assetId: string; linkId: string }): Promise<void> => {
      await api.delete(`assets/${assetId}/share-links/${linkId}`);
    },
    onSuccess: (_data, { assetId }) => {
      queryClient.invalidateQueries({
        queryKey: [...assetQueryKeys.detail(assetId), 'share-links'],
      });
    },
    onError: (error) => {
      logger.error('[Assets] Failed to revoke share link', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
    },
  });
}

// Asset Actions Hooks

/**
 * Publish an asset (change status from draft to ready).
 */
export const usePublishAsset = createFlexibleActionMutation<AssetEntity, { assetId: string }>({
  name: 'PublishAsset',
  basePath: 'assets/{assetId}',
  action: 'publish',
  transformResponse: (response) => (response as ApiResponse<AssetEntity>).data,
  invalidateKeys: (_queryClient, { assetId }) => [
    [...assetQueryKeys.detail(assetId)],
    [...assetQueryKeys.lists()],
  ],
});

/**
 * Archive an asset (soft delete).
 */
export function useArchiveAsset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ assetId, reason }: { assetId: string; reason?: string }) =>
      postLifecycleCommand(assetId, 'archive', reason ? { reason } : {}),
    onSuccess: (_data, { assetId }) => {
      void queryClient.invalidateQueries({ queryKey: assetQueryKeys.detail(assetId) });
      void queryClient.invalidateQueries({ queryKey: searchKeys.all });
    },
  });
}

/**
 * Restore a trashed asset — `POST /assets/{assetId}/restore` with its current `rev`. It
 * returns to the state it was trashed from (active or archived).
 */
export function useRestoreAsset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ assetId }: { assetId: string }) => postLifecycleCommand(assetId, 'restore'),
    onSuccess: (_data, { assetId }) => {
      void queryClient.invalidateQueries({ queryKey: assetQueryKeys.detail(assetId) });
      void queryClient.invalidateQueries({ queryKey: searchKeys.all });
    },
  });
}

/**
 * Duplicate an asset.
 */
export const useDuplicateAsset = createFlexibleActionMutation<
  AssetEntity,
  { assetId: string; name?: string }
>({
  name: 'DuplicateAsset',
  basePath: 'assets/{assetId}',
  action: 'duplicate',
  transformResponse: (response) => (response as ApiResponse<AssetEntity>).data,
  invalidateKeys: () => [[...assetQueryKeys.lists()]],
});

/**
 * Move asset to a collection.
 */
export const useMoveAssetToCollection = createFlexibleActionMutation<
  void,
  { assetId: string; collectionId: string }
>({
  name: 'MoveAssetToCollection',
  basePath: 'assets/{assetId}',
  action: 'move',
  invalidateKeys: (_queryClient, { assetId }) => [
    [...assetQueryKeys.detail(assetId)],
    [...assetQueryKeys.lists()],
  ],
});

// Bulk Operations

/** Per-asset outcome of `POST /assets/bulk/trash`. */
export interface BulkDeleteAssetResult {
  assetId: string;
  /**
   * `notAttempted`: the server's time budget ran out before this asset started. It was not
   * touched; {@link useBulkDeleteAssets} resubmits it automatically.
   */
  result: 'deleted' | 'notFound' | 'rejected' | 'notAttempted';
  /** Why it did not trash: `NOT_FOUND`, `INVALID_STATE`, `REVISION_CONFLICT`, `NOT_ATTEMPTED`, … */
  code?: string;
  /** The asset's state — on `INVALID_STATE`, the state that blocked it. */
  status?: string;
  scheduledPurgeAt?: number;
  /** Server English; prefer `code` + `status` for what the user sees. */
  message?: string;
}

export interface BulkDeleteAssetsResponse {
  deleted: number;
  failed: number;
  /** Still `notAttempted` after every resubmission round. */
  notAttempted: number;
  results: BulkDeleteAssetResult[];
}

/** Most ids one bulk delete request accepts (the route's own bound). */
export const MAX_BULK_DELETE = 500;

/**
 * How many times ids the server reports `notAttempted` are resubmitted. Each round only
 * runs when the previous one made progress, so a server that can do nothing is not asked
 * forever.
 */
const MAX_BULK_DELETE_ROUNDS = 4;

/**
 * POST the ids, resubmitting any the server did not get to, and merge the answers into
 * one response in the ORIGINAL id order. Exported for tests.
 */
export async function bulkDeleteWithResubmit(
  assetIds: readonly string[],
  post: (ids: string[]) => Promise<BulkDeleteAssetsResponse>
): Promise<BulkDeleteAssetsResponse> {
  const byId = new Map<string, BulkDeleteAssetResult>();
  let pending = [...new Set(assetIds)];
  for (let round = 0; round < MAX_BULK_DELETE_ROUNDS && pending.length > 0; round++) {
    const response = await post(pending);
    for (const r of response.results ?? []) byId.set(r.assetId, r);
    const next = (response.results ?? [])
      .filter((r) => r.result === 'notAttempted')
      .map((r) => r.assetId);
    // No progress at all: stop rather than repeat an identical request.
    if (next.length >= pending.length) break;
    pending = next;
  }
  const results = [...new Set(assetIds)].map(
    (id) =>
      byId.get(id) ??
      // Defensive: an id the server never mentioned is reported, not silently dropped.
      ({ assetId: id, result: 'notAttempted', code: 'NOT_ATTEMPTED' } as BulkDeleteAssetResult)
  );
  const count = (kind: BulkDeleteAssetResult['result']) =>
    results.filter((r) => r.result === kind).length;
  const deleted = count('deleted');
  const notAttempted = count('notAttempted');
  return { deleted, notAttempted, failed: results.length - deleted - notAttempted, results };
}

/**
 * Trash MANY assets — `POST /assets/bulk/trash` with `{ items: [{ assetId, expectedRev }] }` (up to
 * {@link MAX_BULK_DELETE}).
 *
 * Partial success is normal: the response names each asset's outcome (with a `code` saying
 * why one did not delete), and only the ones actually deleted leave the cached lists. Ids the
 * server ran out of time for are resubmitted automatically.
 */
export function useBulkDeleteAssets() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (assetIds: string[]): Promise<BulkDeleteAssetsResponse> =>
      bulkDeleteWithResubmit(assetIds, async (ids) => {
        // Each item names the revision it was read at. Read now rather than trusting a
        // card's copy: a stale one only costs a REVISION_CONFLICT for that asset.
        const items = await Promise.all(
          ids.map(async (assetId) => ({ assetId, expectedRev: await readAssetRev(assetId) }))
        );
        const response = await api.post<ApiResponse<BulkDeleteAssetsResponse>>(
          'assets/bulk/trash',
          { items }
        );
        return response.data;
      }),
    onSuccess: (data) => {
      const deleted = (data.results ?? [])
        .filter((r) => r.result === 'deleted')
        .map((r) => r.assetId);
      removeAssetsFromSearchCaches(queryClient, deleted);
      for (const id of deleted) queryClient.removeQueries({ queryKey: assetQueryKeys.detail(id) });
      void queryClient.invalidateQueries({ queryKey: searchKeys.all });
    },
    onError: (error) => {
      logger.error('[Assets] Bulk delete failed', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
    },
  });
}

/**
 * Bulk move assets to collection.
 */
export function useBulkMoveToCollection() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      assetIds,
      collectionId,
    }: {
      assetIds: string[];
      collectionId: string;
    }): Promise<{ moved: number }> => {
      const response = await api.post<ApiResponse<{ moved: number }>>('assets/bulk/move', {
        assetIds,
        collectionId,
      });
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: assetQueryKeys.all });
    },
    onError: (error) => {
      logger.error('[Assets] Bulk move failed', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
    },
  });
}

// Utility Exports

/**
 * Prefetch an asset detail for faster navigation.
 */
export const prefetchAsset = assetHooks.prefetchDetail;

/**
 * Invalidate all asset queries.
 */
export const invalidateAssets = assetHooks.invalidateAll;

/**
 * Invalidate all asset list queries.
 */
export const invalidateAssetLists = assetHooks.invalidateLists;

/**
 * Set asset data in cache.
 */
export const setAssetData = assetHooks.setDetailData;

/**
 * Query keys for external use.
 */
export const keys = assetHooks.keys;
