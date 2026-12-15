/**
 * useConnectorQueueLive — live queue/DLQ gauges for the connectors surface.
 *
 * Subscribes to the tenant-broadcast realtime channel
 * (`connectors:tenant:{tenantId}`) and applies each `connector.queue_stats`
 * frame straight into the React Query caches, so every mounted card re-renders
 * with fresh numbers (~1s behind the queues) without refetching:
 * - all connectors LIST caches (any filter variant) — the grid;
 * - the connector DETAIL cache — the detail page, if open.
 *
 * `bufferedEventCount` is updated alongside `queueStats.queueDepth` (same
 * queue, same semantics — the header BUFFERED badge stays live too).
 *
 * The same subscription carries `connector.provisioning` frames (a connector being
 * created: its status and `provisioning` block are patched into the same caches; when
 * the run ends the connector is read again, since the frame is only a push and the
 * record is the truth).
 *
 * On reconnect the list + detail families are invalidated (frames missed while
 * offline carry no deltas — the stamped item is authoritative). While the
 * socket is NOT delivering (`refetching`), this hook owns the degrade path
 * itself: it invalidates the list + detail families on a fixed interval so the
 * numbers keep moving even with the socket down (staleTime alone never
 * schedules a refetch).
 *
 * Mount ONCE in the connectors layout route (it subscribes a channel); pages
 * read the connection state via `ConnectorLiveContext` / `useConnectorLive`.
 */

import { createContext, useCallback, useContext, useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useAuthUser } from '@/features/auth';
import {
  useRealtimeChannel,
  type RealtimeChannelState,
  type RealtimeFrame,
} from '@/shared/realtime/useRealtimeChannel';
import { connectorKeys } from '../api';
import { applyProvisioningFrame } from '../model/provisioning';
import type { Connector, ProvisioningState, QueueStats } from '../types';

/** Cadence of the degrade-path refetch while the socket is not delivering. */
const FALLBACK_POLL_MS = 30_000;

/** Wire frame for `connector.queue_stats` (camelCase, producer-scoped). */
interface QueueStatsFrame extends RealtimeFrame {
  connectorId?: string;
  queueDepth?: number;
  sqsDlqDepth?: number;
  lambdaDlqDepth?: number;
  humanReviewPending?: number;
  sampledAt?: string;
}

/** Wire frame for `connector.provisioning` (camelCase). */
interface ProvisioningFrame extends RealtimeFrame {
  connectorId?: string;
  status?: string;
  state?: ProvisioningState;
  step?: number;
  totalSteps?: number;
  stepKey?: string;
  stepKeys?: string[];
  updatedAt?: string;
  error?: { code: string; message: string };
}

const MESSAGE_TYPES = ['connector.queue_stats', 'connector.provisioning'] as const;

function toQueueStats(frame: QueueStatsFrame): QueueStats {
  return {
    queueDepth: frame.queueDepth ?? 0,
    sqsDlqDepth: frame.sqsDlqDepth ?? 0,
    lambdaDlqDepth: frame.lambdaDlqDepth ?? 0,
    humanReviewPending: frame.humanReviewPending ?? 0,
    sampledAt: frame.sampledAt,
  };
}

function applyStats(connector: Connector, stats: QueueStats): Connector {
  return { ...connector, queueStats: stats, bufferedEventCount: stats.queueDepth };
}

export function useConnectorQueueLive(): RealtimeChannelState {
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const tenantId = user?.tenantId;
  const channel = tenantId ? `connectors:tenant:${tenantId}` : null;

  const onMessage = useCallback(
    (frame: QueueStatsFrame & ProvisioningFrame) => {
      const connectorId = frame.connectorId;
      if (!connectorId) return;

      if (frame.type === 'connector.provisioning') {
        queryClient.setQueriesData<Connector[]>({ queryKey: connectorKeys.lists() }, (old) =>
          old?.map((c) => (c.connectorId === connectorId ? applyProvisioningFrame(c, frame) : c))
        );
        queryClient.setQueryData<Connector>(connectorKeys.detail(connectorId), (old) =>
          old ? applyProvisioningFrame(old, frame) : old
        );
        if (frame.state && frame.state !== 'running') {
          // The run ended: the record carries what the frame does not (the settings,
          // the declaration, the connectivity result).
          void queryClient.invalidateQueries({ queryKey: connectorKeys.detail(connectorId) });
          void queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
        }
        return;
      }

      const stats = toQueueStats(frame);

      // Patch every list variant (filtered or not) in place.
      queryClient.setQueriesData<Connector[]>({ queryKey: connectorKeys.lists() }, (old) =>
        old?.map((c) => (c.connectorId === connectorId ? applyStats(c, stats) : c))
      );
      // Patch the detail cache if that connector's page is open.
      queryClient.setQueryData<Connector>(connectorKeys.detail(connectorId), (old) =>
        old ? applyStats(old, stats) : old
      );
    },
    [queryClient]
  );

  const onResubscribe = useCallback(() => {
    // Frames missed while offline carry no deltas — refetch both families so
    // an open detail page resyncs too, not just the grid.
    void queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
    void queryClient.invalidateQueries({ queryKey: connectorKeys.details() });
  }, [queryClient]);

  const state = useRealtimeChannel(channel, {
    onMessage,
    messageTypes: MESSAGE_TYPES,
    onResubscribe,
  });

  // Degrade path: while the socket is not delivering, poll. React Query's
  // staleTime alone never schedules a refetch (only focus/remount do), so
  // without this the gauges silently freeze whenever the socket drops.
  const shouldPoll = state.refetching && !!channel;
  useEffect(() => {
    if (!shouldPoll) return;
    const id = window.setInterval(() => {
      void queryClient.invalidateQueries({ queryKey: connectorKeys.lists() });
      void queryClient.invalidateQueries({ queryKey: connectorKeys.details() });
    }, FALLBACK_POLL_MS);
    return () => window.clearInterval(id);
  }, [shouldPoll, queryClient]);

  return state;
}

/**
 * Connection state of the layout-owned queue-stats subscription, so list and
 * detail pages can render a "live paused" affordance without mounting a
 * second channel subscription.
 */
export const ConnectorLiveContext = createContext<RealtimeChannelState | null>(null);

export function useConnectorLive(): RealtimeChannelState | null {
  return useContext(ConnectorLiveContext);
}
