/**
 * useRunGroupLive — live run-group counts with degrade-to-refetch resilience.
 *
 * Layers a realtime subscription over `useRunGroup`. Socket lifecycle,
 * degrade-to-refetch and resubscribe are delegated to the shared
 * {@link useRealtimeChannel}; this hook keeps only the run-group
 * specifics: the optimistic client-side count nudge on each `execution.status`
 * frame plus a debounced reconciling refetch (the server stays authoritative).
 * On socket loss it degrades to periodic re-query until the group settles.
 * Counts are views — never persisted.
 */

import { useCallback, useMemo, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useRealtimeChannel, type LiveStatus, type RealtimeFrame } from '@/shared/realtime';
import { runGroupKeys, useRunGroup } from '../api/runGroups';
import type { RunGroupDetail } from '../types';

const DEGRADED_REFETCH_MS = 10_000;
const RECONCILE_DEBOUNCE_MS = 1_500;

interface ExecutionStatusMessage {
  type?: string;
  assetId?: string;
  executionId?: string;
  status?: string;
}

export interface RunGroupLiveResult {
  runGroup: RunGroupDetail | undefined;
  isLoading: boolean;
  isError: boolean;
  /** True when the socket is delivering live events. */
  isLive: boolean;
  status: LiveStatus;
  /** Show a "live paused — retrying" affordance. */
  showPausedIndicator: boolean;
}

/** A group is settled when every subject has started (or terminally failed to start). */
function isFullyStarted(group: RunGroupDetail | undefined): boolean {
  if (!group) return false;
  return group.counts.pending === 0;
}

/**
 * Best-effort optimistic nudge of cached counts from a WS status event.
 * The debounced reconciling refetch corrects any drift.
 *
 * A status message names an execution, and may name the owning asset. The execution id
 * identifies one subject exactly; an asset id matches every still-pending subject of that
 * asset (a whole asset and a segment of it are two subjects of one asset), which the
 * reconcile corrects if it over-counts.
 */
export function applyStatusToCache(
  group: RunGroupDetail,
  msg: ExecutionStatusMessage
): RunGroupDetail {
  if (!msg.assetId && !msg.executionId) return group;

  // An execution id the cache already holds names its row exactly. The FIRST frame of a
  // run carries an execution id no row has recorded yet, so it falls back to the asset.
  const knownExecution = Boolean(
    msg.executionId && group.subjects.some((s) => s.executionId === msg.executionId)
  );
  const subjects = group.subjects.map((subject) => {
    const byExecution = Boolean(msg.executionId && subject.executionId === msg.executionId);
    const byAsset =
      !knownExecution &&
      Boolean(
        msg.assetId &&
        subject.ref.kind !== 'entity' &&
        subject.ref.assetId === msg.assetId &&
        subject.status === 'pending'
      );
    if (!byExecution && !byAsset) return subject;
    if (msg.status === 'failed_start') {
      return { ...subject, status: 'failed_start' as const };
    }
    return {
      ...subject,
      status: 'started' as const,
      executionId: msg.executionId ?? subject.executionId,
    };
  });

  const counts = subjects.reduce(
    (acc, subject) => {
      if (subject.status === 'pending') acc.pending += 1;
      else if (subject.status === 'started') acc.started += 1;
      else acc.failedStart += 1;
      return acc;
    },
    { pending: 0, started: 0, failedStart: 0 }
  );

  return { ...group, subjects, counts };
}

/**
 * Live run-group tracking: query + realtime subscription + degrade-to-poll.
 */
export function useRunGroupLive(runGroupId: string | null | undefined): RunGroupLiveResult {
  const queryClient = useQueryClient();

  const channel = runGroupId ? `executions:rungroup:${runGroupId}` : null;
  const key = runGroupId ? runGroupKeys.detail(runGroupId) : null;

  const reconcileTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const scheduleReconcile = useCallback(() => {
    if (!key) return;
    if (reconcileTimer.current) clearTimeout(reconcileTimer.current);
    reconcileTimer.current = setTimeout(() => {
      reconcileTimer.current = null;
      void queryClient.invalidateQueries({ queryKey: key });
    }, RECONCILE_DEBOUNCE_MS);
  }, [key, queryClient]);

  const onMessage = useCallback(
    (frame: RealtimeFrame) => {
      if (!key) return;
      const msg = frame as ExecutionStatusMessage;
      // Optimistic client-side count update…
      queryClient.setQueryData<RunGroupDetail>(key, (prev) =>
        prev ? applyStatusToCache(prev, msg) : prev
      );
      // …then a debounced reconciling refetch (server is authoritative).
      scheduleReconcile();
    },
    [key, queryClient, scheduleReconcile]
  );

  const onResubscribe = useCallback(() => {
    if (key) void queryClient.invalidateQueries({ queryKey: key });
  }, [key, queryClient]);

  const { isLive, status, refetching, showPausedIndicator } = useRealtimeChannel(channel, {
    messageTypes: ['execution.status'],
    onMessage,
    onResubscribe,
  });

  // Poll while the socket is not live, or while the group has executions that
  // have not reached a start decision yet.
  const cached = key ? queryClient.getQueryData<RunGroupDetail>(key) : undefined;
  const settled = isFullyStarted(cached);
  const shouldPoll = Boolean(runGroupId) && (refetching || !settled);

  const query = useRunGroup(runGroupId, {
    refetchInterval: shouldPoll ? DEGRADED_REFETCH_MS : false,
  });

  return useMemo(
    () => ({
      runGroup: query.data,
      isLoading: query.isLoading,
      isError: query.isError,
      isLive,
      status,
      showPausedIndicator,
    }),
    [query.data, query.isLoading, query.isError, isLive, status, showPausedIndicator]
  );
}
