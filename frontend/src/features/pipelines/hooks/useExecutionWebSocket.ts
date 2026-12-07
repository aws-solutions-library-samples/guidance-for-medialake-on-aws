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
 */

import { useCallback } from 'react';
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

  const invalidate = useCallback(() => {
    // Refresh the list + any open detail; cheap and debounced by React Query.
    void queryClient.invalidateQueries({ queryKey: executionKeys.lists() });
    void queryClient.invalidateQueries({ queryKey: executionKeys.details() });
  }, [queryClient]);

  const { isLive, status, refetching, showPausedIndicator } = useRealtimeChannel(channel, {
    messageTypes: EXECUTION_MSG_TYPES,
    onMessage: invalidate,
    onResubscribe: invalidate,
  });

  return { isConnected: isLive, status, refetching, showPausedIndicator };
}
