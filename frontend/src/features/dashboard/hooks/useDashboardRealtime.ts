/**
 * Dashboard Realtime Subscription
 *
 * Subscribes to the dashboard:user:{userId} channel via the existing
 * notifications WebSocket. On DashboardLayoutUpdated messages, invalidates
 * active-dashboard and list queries so cross-device edits are reflected.
 *
 * Follows the same transport contract as useExecutionWebSocket:
 * - subscribe/unsubscribe sent via 'realtime-ws-send' window CustomEvent
 * - inbound frames arrive as 'theme-ws-message' window CustomEvent
 * - lifecycle broadcast via 'realtime-ws-open' / 'realtime-ws-close'
 */

import { useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useAuthUser } from '@/features/auth/store/authStore';
import { logger } from '@/utils/logger';
import { dashboardQueryKeys } from '../api/keys';

const DASHBOARD_MSG_TYPE = 'DashboardLayoutUpdated';

function sendFrame(action: 'subscribe' | 'unsubscribe', channel: string): void {
  window.dispatchEvent(new CustomEvent('realtime-ws-send', { detail: { type: action, channel } }));
}

export function useDashboardRealtime(): void {
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const userId = user?.id;

  const channel = userId ? `dashboard:user:${userId}` : null;

  useEffect(() => {
    if (!channel) return;

    logger.debug('[useDashboardRealtime] subscribing', { channel });

    const invalidate = () => {
      void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
      void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.lists() });
    };

    const onMessage = (e: Event) => {
      const msg = (e as CustomEvent).detail as { type?: string } | undefined;
      if (msg?.type === DASHBOARD_MSG_TYPE) {
        logger.debug('[Dashboard] Realtime update received, invalidating queries');
        invalidate();
      }
    };

    const onOpen = () => {
      sendFrame('subscribe', channel);
      invalidate();
    };

    const onClose = () => {
      logger.debug('[useDashboardRealtime] socket closed');
    };

    window.addEventListener('theme-ws-message', onMessage);
    window.addEventListener('realtime-ws-open', onOpen);
    window.addEventListener('realtime-ws-close', onClose);

    if ((window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected) {
      onOpen();
    } else {
      sendFrame('subscribe', channel);
    }

    return () => {
      sendFrame('unsubscribe', channel);
      window.removeEventListener('theme-ws-message', onMessage);
      window.removeEventListener('realtime-ws-open', onOpen);
      window.removeEventListener('realtime-ws-close', onClose);
      logger.debug('[useDashboardRealtime] unsubscribed', { channel });
    };
  }, [channel, queryClient]);
}
