/**
 * Realtime notification toasts — turns incoming notifications into toasts
 * without overwhelming the user.
 *
 * - Normal traffic: one toast per notification, as before. Failures use the
 *   error style but expire after REALTIME_FAILURE_TOAST_MS (the notification
 *   center is the durable record), so a run of failures cannot pin every slot.
 * - Bursts (see `toastBurstGate`): a single "N new notifications" summary toast
 *   with a "View all" action that opens the notification center, where the
 *   notifications are listed and grouped. The summary is refreshed in place at
 *   most once per SUMMARY_REFRESH_MS, so it is not remounted under the cursor on
 *   every message.
 *
 * Non-React so the WebSocket hook can own one per mount and tests can drive it
 * with fake timers.
 */

import { i18n } from '@/i18n';
import { toast } from '@/shared/toast';
import { getNotificationUIActions } from '../store';
import type { Notification } from '../types';
import { BURST_QUIET_MS, createToastBurstGate } from './toastBurstGate';

/** Fired when a toast's action follows a notification link; AppLayout routes it. */
export const NOTIFICATION_NAVIGATE_EVENT = 'notification-navigate';

/** Stable id of the burst summary toast (replaced in place, never stacked). */
export const SUMMARY_TOAST_ID = 'notifications:burst-summary';

/** How long a realtime failure toast stays up (ms). */
export const REALTIME_FAILURE_TOAST_MS = 10_000;

/** Minimum time between summary toast refreshes during a burst (ms). */
export const SUMMARY_REFRESH_MS = 1_000;

export interface NotificationToastPresenter {
  /** Show (or fold into the summary) one notification routed to the toast channel. */
  present: (notification: Notification) => void;
  /** Cancel pending refreshes and forget burst state. */
  dispose: () => void;
}

/** Field lookups that accept the realtime envelope's snake_case as well. */
function fields(notification: Notification) {
  const raw = notification as unknown as { action_url?: string; notification_id?: string };
  const primary = notification.actions?.find((a) => a.kind === 'navigate');
  return {
    id: notification.notificationId ?? raw.notification_id,
    // The primary action's own link (a ready download's Download), else the
    // notification's link.
    target: primary?.url ?? notification.actionUrl ?? raw.action_url,
    label: primary?.label,
  };
}

function showIndividual(notification: Notification): void {
  const { id, target, label } = fields(notification);
  const failed = notification.type === 'job_failed';
  const show = failed ? toast.error : toast.info;
  show(notification.title, {
    // Keyed by notification, so a frame the server redelivers after a failed
    // send replaces its toast rather than stacking a second one.
    ...(id ? { id: `notification:${id}` } : {}),
    ...(failed ? { duration: REALTIME_FAILURE_TOAST_MS } : {}),
    description: notification.body,
    ...(target
      ? {
          action: {
            label: label ?? 'View',
            onClick: () =>
              window.dispatchEvent(
                new CustomEvent(NOTIFICATION_NAVIGATE_EVENT, { detail: { url: target } })
              ),
          },
        }
      : {}),
  });
}

export function createNotificationToastPresenter(
  now: () => number = Date.now
): NotificationToastPresenter {
  const gate = createToastBurstGate(now);
  let pending: { count: number; failed: number } | null = null;
  let refreshTimer: ReturnType<typeof setTimeout> | null = null;
  /** True while we replace the summary ourselves, so its onClose is not a user dismissal. */
  let replacing = false;

  const showSummary = ({ count, failed }: { count: number; failed: number }) => {
    replacing = true;
    try {
      toast.info(i18n.t('notifications:TOAST.BURST_TITLE', { count }), {
        id: SUMMARY_TOAST_ID,
        // Matches the quiet period: the summary outlives the last refresh by at
        // least as long as the burst does, so expiry means the burst is over.
        duration: BURST_QUIET_MS,
        description:
          failed > 0
            ? i18n.t('notifications:TOAST.BURST_FAILED', { count: failed })
            : i18n.t('notifications:TOAST.BURST_DESCRIPTION'),
        action: {
          label: i18n.t('notifications:TOAST.VIEW_ALL'),
          onClick: () => {
            toast.dismiss(SUMMARY_TOAST_ID);
            getNotificationUIActions().openPanel();
          },
        },
        onClose: () => {
          if (replacing) return;
          // The user closed it (or it expired after the burst ended): drop any
          // queued refresh so it does not reappear.
          gate.summaryDismissed();
          pending = null;
        },
      });
    } finally {
      replacing = false;
    }
  };

  const scheduleRefresh = () => {
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      if (!pending) return;
      const next = pending;
      pending = null;
      showSummary(next);
      scheduleRefresh();
    }, SUMMARY_REFRESH_MS);
  };

  return {
    present(notification) {
      const decision = gate.admit({ failed: notification.type === 'job_failed' });
      if (decision.kind === 'individual') {
        showIndividual(notification);
        return;
      }
      if (decision.kind === 'suppressed') {
        pending = null;
        return;
      }
      const totals = { count: decision.count, failed: decision.failed };
      if (refreshTimer) {
        // Inside the refresh interval: remember the latest totals for the next tick.
        pending = totals;
        return;
      }
      showSummary(totals);
      scheduleRefresh();
    },
    dispose() {
      if (refreshTimer) clearTimeout(refreshTimer);
      refreshTimer = null;
      pending = null;
      gate.reset();
    },
  };
}
