/**
 * useAssetStatusLive — live asset status over the shared realtime socket.
 *
 * Subscribes the tenant-coarse `assets:tenant:{tenantId}` channel through
 * useRealtimeChannel (the generalized transport riding the app-shell
 * socket). Each valid `asset.status` frame:
 *
 * 1. PATCHES every cached asset/search list in place
 *    (queryClient.setQueriesData) so visible cards flip immediately
 *    without a refetch, and
 * 2. schedules a DEBOUNCED invalidate (2s) so the server remains the
 *    source of truth once the burst settles.
 *
 * Reconnects resync via invalidate (onResubscribe). If the backend never
 * emits `asset.status` frames this hook is a silent no-op — no polling.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useAuthUser } from '@/features/auth';
import {
  DEGRADED_POLL_MS,
  useRealtimeChannel,
  type RealtimeChannelState,
} from '@/shared/realtime/useRealtimeChannel';
import { assetQueryKeys } from '@/features/assets/api';
import { searchKeys } from '@/features/search/api';
import { isAssetStatusFrame, ASSET_STATUS_FRAME_TYPE, type AssetStatusFrame } from './wsContract';

const INVALIDATE_DEBOUNCE_MS = 2000;

/**
 * Structurally patch any cached list/infinite-list payload: any object in
 * the tree whose `assetId` or `id` matches gets the new status/progress.
 * Pure — returns a new structure only along changed paths (exported for
 * tests).
 */
export function patchCachedAsset<T>(data: T, frame: AssetStatusFrame): T {
  if (Array.isArray(data)) {
    let changed = false;
    const next = data.map((entry) => {
      const patched = patchCachedAsset(entry, frame);
      if (patched !== entry) changed = true;
      return patched;
    });
    return (changed ? next : data) as T;
  }

  if (typeof data === 'object' && data !== null) {
    const record = data as Record<string, unknown>;

    // A matching asset row (raw backend item or search hit).
    if (record.assetId === frame.assetId || record.id === frame.assetId) {
      return {
        ...record,
        status: frame.status,
        ...(frame.progress !== undefined ? { progress: frame.progress } : {}),
      } as T;
    }

    // Recurse into list-bearing containers only (pages / data / items) —
    // full-tree recursion would walk every metadata blob for nothing.
    let changed = false;
    const next: Record<string, unknown> = { ...record };
    for (const key of ['pages', 'data', 'items'] as const) {
      if (key in record) {
        const patched = patchCachedAsset(record[key], frame);
        if (patched !== record[key]) {
          next[key] = patched;
          changed = true;
        }
      }
    }
    return (changed ? next : data) as T;
  }

  return data;
}

/** Apply one frame to every asset/search list cache (exported for tests). */
export function applyStatusFrame(queryClient: QueryClient, frame: AssetStatusFrame): void {
  queryClient.setQueriesData({ queryKey: assetQueryKeys.all }, (data: unknown) =>
    data === undefined ? data : patchCachedAsset(data, frame)
  );
  queryClient.setQueriesData({ queryKey: searchKeys.all }, (data: unknown) =>
    data === undefined ? data : patchCachedAsset(data, frame)
  );
}

export function useAssetStatusLive(): RealtimeChannelState {
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const tenantId = user?.tenantId;
  const channel = tenantId ? `assets:tenant:${tenantId}` : null;

  const invalidateTimer = useRef<number | undefined>(undefined);

  const scheduleInvalidate = useCallback(() => {
    window.clearTimeout(invalidateTimer.current);
    invalidateTimer.current = window.setTimeout(() => {
      void queryClient.invalidateQueries({ queryKey: assetQueryKeys.all });
      void queryClient.invalidateQueries({ queryKey: searchKeys.all });
    }, INVALIDATE_DEBOUNCE_MS);
  }, [queryClient]);

  useEffect(() => () => window.clearTimeout(invalidateTimer.current), []);

  return useRealtimeChannel(channel, {
    messageTypes: [ASSET_STATUS_FRAME_TYPE],
    onMessage: (frame) => {
      if (!isAssetStatusFrame(frame)) return;
      applyStatusFrame(queryClient, frame);
      scheduleInvalidate();
    },
    // Frames may have been missed while disconnected — resync from server.
    onResubscribe: () => {
      void queryClient.invalidateQueries({ queryKey: assetQueryKeys.all });
      // The cards on a search page read the search cache, which a status frame
      // patches in place; with no frames it has to be refetched too.
      void queryClient.invalidateQueries({ queryKey: searchKeys.all });
    },
    // No socket (a private deployment): cards still leave "processing" on their own.
    // Half the usual rate: this refetches the open asset list or search.
    pollWhileDegradedMs: DEGRADED_POLL_MS * 2,
  });
}
