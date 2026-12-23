/**
 * useCollectionsTenantLive: the tenant refresh hint.
 *
 * `collections:tenant:{tenantId}` carries one message and no data: a hint that something in
 * the tenant's collections changed (a collection created, moved, deleted or shared with
 * someone). It never names a collection or a count, so the only safe response is to refetch
 * the list views the caller has open. Hints arrive in bursts, so refetches are debounced.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useAuthUser } from '@/features/auth';
import {
  DEGRADED_POLL_MS,
  useRealtimeChannel,
  type RealtimeChannelState,
} from '@/shared/realtime/useRealtimeChannel';
import { invalidateCollectionListViews } from '../api/collections';
import { collectionKeys } from '../api/keys';
import { COLLECTION_TENANT_MESSAGE_TYPES } from '../types';

export const COLLECTIONS_REFRESH_DEBOUNCE_MS = 500;

export const collectionsTenantChannel = (tenantId: string): string =>
  `collections:tenant:${tenantId}`;

/** What a refresh hint invalidates: every list view, never a single collection's detail. */
export function refreshCollectionLists(queryClient: QueryClient): Promise<unknown> {
  return Promise.all([
    invalidateCollectionListViews(queryClient),
    queryClient.invalidateQueries({ queryKey: collectionKeys.allByItem() }),
  ]);
}

export function useCollectionsTenantLive(): RealtimeChannelState {
  const queryClient = useQueryClient();
  const tenantId = useAuthUser()?.tenantId;
  const channel = tenantId ? collectionsTenantChannel(tenantId) : null;
  const timer = useRef<number | undefined>(undefined);

  const scheduleRefresh = useCallback(() => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      void refreshCollectionLists(queryClient);
    }, COLLECTIONS_REFRESH_DEBOUNCE_MS);
  }, [queryClient]);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  return useRealtimeChannel(channel, {
    messageTypes: COLLECTION_TENANT_MESSAGE_TYPES,
    onMessage: scheduleRefresh,
    onResubscribe: () => void refreshCollectionLists(queryClient),
    // No socket (a private deployment): the collection lists still follow changes.
    pollWhileDegradedMs: DEGRADED_POLL_MS,
  });
}
