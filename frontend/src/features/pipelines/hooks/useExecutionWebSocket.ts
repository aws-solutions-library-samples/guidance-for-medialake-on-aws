/**
 * useExecutionWebSocket — subscribe to execution events with live resilience.
 *
 * Now a thin wrapper over the shared {@link useRealtimeChannel}: it
 * selects the executions channel and maps execution frames to a query
 * invalidation. All socket lifecycle / degrade-to-refetch / resubscribe logic
 * lives in the shared hook, so this file carries only executions-specific
 * concerns (channel selection + what to invalidate).
 *
 * Channel: a specific pipeline (`executions:pipeline:{id}`) when `pipelineId`
 * is given, else the tenant-wide hub channel (`executions:tenant:{tenantId}`).
 *
 * ## Invalidations are coalesced
 *
 * Every `execution.status` / `execution.step` frame used to invalidate every
 * execution list and every open run, immediately. React Query does NOT debounce
 * that: each invalidation refetches every loaded page of an active list, and its
 * default `cancelRefetch` cancels the request in flight and starts another, so
 * nothing ever merged. A bucket sync of thousands of objects sends thousands of
 * step frames a minute; one open Execution History tab then sent its list query
 * about 33 times a second, went past the WAF's per-IP rate limit, and the whole
 * site answered 403 for that user (seen on a test deployment).
 *
 * Now a burst of frames causes ONE invalidation, at most once per
 * {@link INVALIDATE_WINDOW_MS}, and an invalidation that finds a refetch already in
 * flight reuses it instead of restarting it. The first frame after a quiet spell
 * still refreshes at once, so a single run finishing shows up immediately.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useAuthUser } from '@/features/auth';
import { executionKeys } from '../api/executions';
import { useRealtimeChannel, type LiveStatus } from '@/shared/realtime';

interface ExecutionWebSocketResult {
  isConnected: boolean;
  status: LiveStatus;
  /** UI should poll while true (socket not delivering). */
  refetching: boolean;
  /** Show a "live paused — retrying" affordance. */
  showPausedIndicator: boolean;
}

/** Realtime message types the executions surfaces care about. */
const EXECUTION_MSG_TYPES = ['execution.status', 'execution.step'] as const;

/**
 * The shortest gap between two invalidations. Long enough that a busy sync costs
 * a list refresh every few seconds rather than many per second; short enough that
 * a run on screen still looks live.
 */
export const INVALIDATE_WINDOW_MS = 3000;

/**
 * Subscribe to pipeline execution status events with degrade-to-refetch and
 * resync-on-reconnect resilience. Pass a `pipelineId` to scope to one pipeline;
 * omit it on the tenant-wide Executions Hub.
 */
export function useExecutionWebSocket(pipelineId?: string): ExecutionWebSocketResult {
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const tenantId = user?.tenantId;

  const channel = pipelineId
    ? `executions:pipeline:${pipelineId}`
    : tenantId
      ? `executions:tenant:${tenantId}`
      : null;

  const invalidateNow = useCallback(() => {
    // `cancelRefetch: false`: a refetch already in flight is reused, not
    // cancelled and restarted.
    void queryClient.invalidateQueries(
      { queryKey: executionKeys.lists() },
      { cancelRefetch: false }
    );
    void queryClient.invalidateQueries(
      { queryKey: executionKeys.details() },
      { cancelRefetch: false }
    );
  }, [queryClient]);

  // Leading-and-trailing coalescing: the first frame after a quiet window
  // refreshes at once; frames inside the window are folded into one refresh at
  // its end.
  const lastRunRef = useRef(0);
  const pendingRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (pendingRef.current) clearTimeout(pendingRef.current);
    },
    []
  );
  const invalidate = useCallback(() => {
    if (pendingRef.current) return; // a refresh is already scheduled
    const wait = lastRunRef.current + INVALIDATE_WINDOW_MS - Date.now();
    if (wait <= 0) {
      lastRunRef.current = Date.now();
      invalidateNow();
      return;
    }
    pendingRef.current = setTimeout(() => {
      pendingRef.current = null;
      lastRunRef.current = Date.now();
      invalidateNow();
    }, wait);
  }, [invalidateNow]);

  const { isLive, status, refetching, showPausedIndicator } = useRealtimeChannel(channel, {
    messageTypes: EXECUTION_MSG_TYPES,
    onMessage: invalidate,
    // A resubscribe means frames may have been missed: refresh now, unthrottled.
    onResubscribe: invalidateNow,
  });

  return { isConnected: isLive, status, refetching, showPausedIndicator };
}
