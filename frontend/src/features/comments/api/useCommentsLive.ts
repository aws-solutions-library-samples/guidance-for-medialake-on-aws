/**
 * useCommentsLive — apply realtime comment frames to the query cache.
 *
 * Subscribes to the OWNER channel `comments:{ownerKind}:{ownerId}` — one channel per
 * asset carries every thread on it, the asset's own and each segment's —
 * and patches the owner's comment list cache on create/update/delete so open
 * threads update live without a refetch. Frames carry `subjectKey` so a surface
 * showing one segment's thread can filter. Realtime is an enhancement: on socket
 * loss the returned state degrades and callers keep working from the fetched list.
 */

import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  DEGRADED_POLL_MS,
  useRealtimeChannel,
  type RealtimeChannelState,
  type RealtimeFrame,
} from '@/shared/realtime/useRealtimeChannel';
import type { Comment, SubjectType } from '../types';
import { commentKeys } from './commentKeys';

const MESSAGE_TYPES = ['comment.created', 'comment.updated', 'comment.deleted'] as const;

export function useCommentsLive(
  subjectType: SubjectType,
  subjectId: string | undefined
): RealtimeChannelState {
  const queryClient = useQueryClient();
  const channel = subjectId ? `comments:${subjectType}:${subjectId}` : null;
  const listKey = commentKeys.list(subjectType, subjectId ?? '');

  const onMessage = useCallback(
    (frame: RealtimeFrame) => {
      const comment = frame as unknown as Comment;
      if (!comment.commentId) return;
      // Belt and braces with the hook's channel filter: a frame for another
      // OWNER must never be appended to this thread. A segment of this asset belongs
      // here — its owning asset is this one. Same id check useConnectorQueueLive
      // applies with connectorId.
      const owner =
        comment.subject && comment.subject.kind !== 'entity'
          ? comment.subject.assetId
          : comment.subject?.entityId;
      const ownerKind = comment.subject?.kind === 'entity' ? 'entity' : 'asset';
      if (comment.subject && (owner !== subjectId || ownerKind !== subjectType)) {
        return;
      }
      queryClient.setQueryData<Comment[]>(listKey, (old) => {
        const list = old ?? [];
        const idx = list.findIndex((c) => c.commentId === comment.commentId);
        if (frame.type === 'comment.deleted') {
          // Tombstoned rows keep their place (body already blanked server-side);
          // a hard-deleted leaf is removed.
          if (idx < 0) return list;
          return comment.deleted
            ? list.map((c) => (c.commentId === comment.commentId ? comment : c))
            : list.filter((c) => c.commentId !== comment.commentId);
        }
        if (idx >= 0) {
          return list.map((c) => (c.commentId === comment.commentId ? comment : c));
        }
        return [...list, comment];
      });
    },
    [queryClient, listKey, subjectId, subjectType]
  );

  const onResubscribe = useCallback(() => {
    // Frames missed while offline are not replayed — refetch to resync.
    void queryClient.invalidateQueries({ queryKey: listKey });
  }, [queryClient, listKey]);

  return useRealtimeChannel(channel, {
    onMessage,
    messageTypes: MESSAGE_TYPES,
    onResubscribe,
    // No socket (a private deployment): other people's comments still arrive.
    pollWhileDegradedMs: DEGRADED_POLL_MS,
  });
}
