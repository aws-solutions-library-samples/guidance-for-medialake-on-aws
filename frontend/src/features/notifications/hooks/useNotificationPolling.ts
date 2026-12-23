/**
 * Notification Polling Fallback
 *
 * Notifications normally arrive on the realtime WebSocket, which shows the
 * toast, refreshes the bell and tells the chat panel and the downloads tray
 * that a job finished. Where the socket cannot connect (a private deployment
 * has no WebSocket endpoint the browser can reach), none of that happened: the
 * bell's count caught up on its own slow poll and nothing else moved.
 *
 * While the socket is not connected this hook reads the unread notifications
 * now and then and treats each one it has not seen as if it had just arrived
 * on the socket. It stops the moment the socket connects.
 */

import { useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { notificationApi } from '../api/client';
import { notificationKeys } from '../api/keys';
import { routeNotification, type ToastPreferences } from '../utils/channelRouter';
import { createNotificationToastPresenter } from '../utils/notificationToasts';
import type { Notification } from '../types';
import { logger } from '@/utils/logger';

/** How often unread notifications are read while the socket is not connected. */
export const NOTIFICATION_POLL_MS = 20_000;

/**
 * How long to wait for the socket before the first read. A socket that connects
 * inside this window (the usual, public case) costs no request at all.
 */
export const NOTIFICATION_POLL_START_DELAY_MS = 5_000;

/** Unread notifications read per poll. A burst larger than this shows in the bell only. */
export const NOTIFICATION_POLL_PAGE_SIZE = 25;

export interface UseNotificationPollingOptions {
  /** True while signed in and the realtime socket is not connected. */
  enabled: boolean;
  /** The user's toast preferences (the socket path gets these decided server-side). */
  toastPreferences?: ToastPreferences;
}

/**
 * The notifications in `unread` not yet in `seen`, oldest first, and records them.
 * The first call (`seen` empty and `baseline` true) records everything and returns
 * nothing: what was already unread when polling began is not news.
 */
export function takeUnseen(
  unread: readonly Notification[],
  seen: Set<string>,
  baseline: boolean
): Notification[] {
  const fresh: Notification[] = [];
  for (const notification of unread) {
    if (seen.has(notification.notificationId)) continue;
    seen.add(notification.notificationId);
    if (!baseline) fresh.push(notification);
  }
  return fresh.sort((a, b) => new Date(a.createdAt).getTime() - new Date(b.createdAt).getTime());
}

export function useNotificationPolling({
  enabled,
  toastPreferences,
}: UseNotificationPollingOptions): void {
  const queryClient = useQueryClient();
  const toastPreferencesRef = useRef(toastPreferences);
  useEffect(() => {
    toastPreferencesRef.current = toastPreferences;
  }, [toastPreferences]);

  useEffect(() => {
    if (!enabled) return;

    const presenter = createNotificationToastPresenter();
    const seen = new Set<string>();
    let baseline = true;
    let stopped = false;
    let inFlight = false;

    const poll = async () => {
      if (stopped || inFlight || document.visibilityState === 'hidden') return;
      inFlight = true;
      try {
        const response = await notificationApi.list({
          read: false,
          pageSize: NOTIFICATION_POLL_PAGE_SIZE,
        });
        if (stopped) return;
        const fresh = takeUnseen(response.data.items, seen, baseline);
        baseline = false;
        if (fresh.length === 0) return;

        for (const notification of fresh) {
          const channels = routeNotification(notification, toastPreferencesRef.current);
          if (channels.includes('toast')) presenter.present(notification);
          // The same fan-out the socket does: the chat panel and the downloads
          // tray react to a finished job.
          if (notification.type === 'job_completed' || notification.type === 'job_failed') {
            window.dispatchEvent(
              new CustomEvent('workflow-notification', { detail: notification })
            );
          }
        }
        const opts = { cancelRefetch: false };
        void queryClient.invalidateQueries({ queryKey: notificationKeys.lists() }, opts);
        void queryClient.invalidateQueries({ queryKey: notificationKeys.unreadCount() }, opts);
        void queryClient.invalidateQueries({ queryKey: notificationKeys.summary() }, opts);
      } catch (error) {
        // A failed poll is retried on the next tick; it must not surface as an error.
        logger.debug('[NotificationPolling] poll failed', { error });
      } finally {
        inFlight = false;
      }
    };

    let interval: ReturnType<typeof setInterval> | undefined;
    const start = setTimeout(() => {
      void poll();
      interval = setInterval(() => void poll(), NOTIFICATION_POLL_MS);
    }, NOTIFICATION_POLL_START_DELAY_MS);
    const onVisible = () => {
      if (document.visibilityState === 'visible' && interval !== undefined) void poll();
    };
    document.addEventListener('visibilitychange', onVisible);

    return () => {
      stopped = true;
      clearTimeout(start);
      if (interval !== undefined) clearInterval(interval);
      document.removeEventListener('visibilitychange', onVisible);
      presenter.dispose();
    };
  }, [enabled, queryClient]);
}
