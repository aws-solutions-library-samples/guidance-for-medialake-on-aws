/**
 * Dashboard Realtime Subscription
 *
 * Subscribes to the dashboard:user:{userId} channel on the shared realtime
 * socket. On DashboardLayoutUpdated messages, invalidates active-dashboard and
 * list queries so cross-device edits are reflected.
 *
 * Rides {@link useRealtimeChannel}: it resyncs on reconnect, and while the socket
 * is not delivering (a private deployment has no WebSocket endpoint the browser
 * can reach) it polls, so an edit made on another device still shows up.
 */

import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useAuthUser } from '@/features/auth/store/authStore';
import { DEGRADED_POLL_MS, useRealtimeChannel } from '@/shared/realtime';
import { dashboardQueryKeys } from '../api/keys';

const DASHBOARD_MSG_TYPES = ['DashboardLayoutUpdated'] as const;

export function useDashboardRealtime(): void {
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const userId = user?.id;

  const channel = userId ? `dashboard:user:${userId}` : null;

  const invalidate = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
    void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.lists() });
  }, [queryClient]);

  useRealtimeChannel(channel, {
    messageTypes: DASHBOARD_MSG_TYPES,
    onMessage: invalidate,
    onResubscribe: invalidate,
    // A layout changes rarely: half the usual rate.
    pollWhileDegradedMs: DEGRADED_POLL_MS * 2,
  });
}
