/**
 * useCollectionLive: keep one open collection fresh from its realtime channel.
 *
 * Subscribes `collections:collection:{id}` (pattern: `useCommentsLive`). Frames are
 * invalidation-grade: the server sends no data a subscriber could not read through the API,
 * so each frame only invalidates the queries it can have changed:
 *
 * - `collections.membership_changed`: the items and their counts, the collection row (counts,
 *   cover, `myPermission`), grants, children, and by-item lookups.
 * - `collections.order_changed`: the item pages only.
 * - `collections.rule_state_changed`: the rules, plus the items and the collection row, since
 *   a backfill adds and removes items.
 *
 * A reconnect refetches the lot, because frames sent while offline are not replayed.
 */

import { useCallback } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import {
  DEGRADED_POLL_MS,
  useRealtimeChannel,
  type RealtimeChannelState,
  type RealtimeFrame,
} from '@/shared/realtime/useRealtimeChannel';
import { collectionKeys } from '../api/keys';
import { COLLECTION_MESSAGE_TYPES, type CollectionMessageType } from '../types';

export const collectionChannel = (collectionId: string): string =>
  `collections:collection:${collectionId}`;

/** The query keys one message type can have changed. */
export function keysForMessage(
  type: CollectionMessageType,
  collectionId: string
): (readonly unknown[])[] {
  switch (type) {
    case 'collections.membership_changed':
      return [
        collectionKeys.items(collectionId),
        collectionKeys.detail(collectionId),
        collectionKeys.grants(collectionId),
        collectionKeys.children(collectionId),
        collectionKeys.allByItem(),
      ];
    case 'collections.order_changed':
      return [collectionKeys.items(collectionId)];
    case 'collections.rule_state_changed':
      return [
        collectionKeys.rules(collectionId),
        collectionKeys.items(collectionId),
        collectionKeys.detail(collectionId),
      ];
  }
}

function isCollectionMessage(type: string | undefined): type is CollectionMessageType {
  return (COLLECTION_MESSAGE_TYPES as readonly string[]).includes(type ?? '');
}

/** Apply one frame to the cache. Exported so the invalidation map can be tested directly. */
export function applyCollectionFrame(
  queryClient: QueryClient,
  collectionId: string,
  frame: RealtimeFrame
): void {
  if (!isCollectionMessage(frame.type)) return;
  // A frame for another collection must never refresh this one (belt and braces with the
  // hook's channel filter).
  if (typeof frame.collectionId === 'string' && frame.collectionId !== collectionId) return;
  for (const queryKey of keysForMessage(frame.type, collectionId)) {
    void queryClient.invalidateQueries({ queryKey });
  }
}

export function useCollectionLive(collectionId: string | undefined): RealtimeChannelState {
  const queryClient = useQueryClient();
  const channel = collectionId ? collectionChannel(collectionId) : null;

  const onMessage = useCallback(
    (frame: RealtimeFrame) => {
      if (collectionId) applyCollectionFrame(queryClient, collectionId, frame);
    },
    [queryClient, collectionId]
  );

  const onResubscribe = useCallback(() => {
    if (!collectionId) return;
    void queryClient.invalidateQueries({ queryKey: collectionKeys.scope(collectionId) });
    void queryClient.invalidateQueries({ queryKey: collectionKeys.children(collectionId) });
  }, [queryClient, collectionId]);

  return useRealtimeChannel(channel, {
    onMessage,
    messageTypes: COLLECTION_MESSAGE_TYPES,
    onResubscribe,
    // No socket (a private deployment): the open collection still follows changes.
    pollWhileDegradedMs: DEGRADED_POLL_MS,
  });
}
