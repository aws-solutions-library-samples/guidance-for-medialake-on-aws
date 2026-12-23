/**
 * Channel Router Utility
 *
 * Determines which notification channels (toast, notification center)
 * should be used for each notification based on type and priority.
 */

import type { Notification, NotificationType } from '../types';

/**
 * Notification delivery channels.
 */
export type Channel = 'toast' | 'notification_center' | 'realtime_indicator';

/**
 * Routing configuration for a notification type.
 */
export interface RoutingConfig {
  /** Whether to show a toast notification */
  toast: boolean;
  /** Whether to show in notification center */
  notificationCenter: boolean;
  /** Whether to persist to DynamoDB */
  persist: boolean;
}

/**
 * Routing table mapping notification types to their default channels.
 *
 * Based on the routing rules:
 * - job_started: Real-time indicator only (no toast, no persistence)
 * - job_progress: Real-time indicator only (no toast, no persistence)
 * - job_completed: Toast + Notification Center
 * - job_failed: Toast (danger) + Notification Center
 * - comment_added: Notification Center only
 * - comment_mention: Toast + Notification Center
 * - approval_requested: Toast + Notification Center
 * - approval_granted: Toast + Notification Center
 * - approval_rejected: Toast + Notification Center
 * - asset_shared: Notification Center only
 * - system_announcement: Toast + Notification Center
 * - entity_view_superseded: Notification Center only (news for a view author,
 *   not an interruption — mirrors the backend ROUTING_TABLE)
 * - pipeline_message: Notification Center only (a message from a pipeline step)
 * - integration_authorization_lost: Toast + Notification Center (connectors stop
 *   until an administrator reconnects)
 */
export const ROUTING_TABLE: Record<NotificationType, RoutingConfig> = {
  job_started: { toast: false, notificationCenter: false, persist: false },
  job_progress: { toast: false, notificationCenter: false, persist: false },
  job_completed: { toast: true, notificationCenter: true, persist: true },
  job_failed: { toast: true, notificationCenter: true, persist: true },
  comment_added: { toast: false, notificationCenter: true, persist: true },
  comment_mention: { toast: true, notificationCenter: true, persist: true },
  approval_requested: { toast: true, notificationCenter: true, persist: true },
  approval_granted: { toast: true, notificationCenter: true, persist: true },
  approval_rejected: { toast: true, notificationCenter: true, persist: true },
  asset_shared: { toast: false, notificationCenter: true, persist: true },
  system_announcement: { toast: true, notificationCenter: true, persist: true },
  entity_view_superseded: { toast: false, notificationCenter: true, persist: true },
  download_restore_started: { toast: false, notificationCenter: true, persist: true },
  collection_granted: { toast: false, notificationCenter: true, persist: true },
  integration_authorization_lost: { toast: true, notificationCenter: true, persist: true },
  pipeline_message: { toast: false, notificationCenter: true, persist: true },
};

/**
 * User toast preferences (mirrors the backend ``NotificationPreferences``
 * toast fields). When omitted, toast defaults to enabled (backwards compatible).
 */
export interface ToastPreferences {
  /** Master switch for ephemeral toast popups. */
  toastEnabled?: boolean;
  /** Types for which toast is suppressed even when the master switch is on. */
  toastDisabledTypes?: NotificationType[];
}

/**
 * Whether a toast may be shown for a type given the user's preferences.
 * Mirrors the backend ``NotificationPreferences.is_toast_enabled`` so the client
 * and server agree; the server is authoritative (it already omits the toast
 * channel), this is the client-side belt-and-braces gate.
 */
export function isToastAllowed(type: NotificationType, prefs?: ToastPreferences): boolean {
  if (!prefs) return true;
  if (prefs.toastEnabled === false) return false;
  return !(prefs.toastDisabledTypes ?? []).includes(type);
}

/**
 * Determines which channels a notification should be routed to.
 *
 * Priority overrides:
 * - High priority: Always includes toast regardless of type defaults
 * - Low priority: Never includes toast regardless of type defaults
 *
 * Toast is additionally gated by the user's toast preferences: an
 * explicit opt-out (master off or type muted) suppresses the toast channel even
 * for HIGH priority, matching the backend router.
 *
 * @param notification - The notification to route
 * @param prefs - Optional user toast preferences
 * @returns Array of channels the notification should be delivered to
 */
export function routeNotification(notification: Notification, prefs?: ToastPreferences): Channel[] {
  const config = ROUTING_TABLE[notification.type];
  const channels: Channel[] = [];
  const toastAllowed = isToastAllowed(notification.type, prefs);

  // Handle priority overrides first
  if (notification.priority === 'high') {
    // High priority shows toast — unless the user opted out.
    if (toastAllowed) {
      channels.push('toast');
    }
    if (config.notificationCenter) {
      channels.push('notification_center');
    }
    return channels;
  }

  if (notification.priority === 'low') {
    // Low priority never shows toast
    if (config.notificationCenter) {
      channels.push('notification_center');
    }
    return channels;
  }

  // Normal priority: use default routing
  if (config.toast && toastAllowed) {
    channels.push('toast');
  }
  if (config.notificationCenter) {
    channels.push('notification_center');
  }

  return channels;
}

/**
 * Determines if a notification type should be persisted to storage.
 *
 * @param type - The notification type
 * @returns true if the notification should be persisted
 *
 * @example
 * ```ts
 * shouldPersist('job_started'); // false
 * shouldPersist('job_completed'); // true
 * ```
 */
export function shouldPersist(type: NotificationType): boolean {
  return ROUTING_TABLE[type]?.persist ?? true;
}

/**
 * Gets the routing configuration for a notification type.
 *
 * @param type - The notification type
 * @returns The routing configuration
 */
export function getRoutingConfig(type: NotificationType): RoutingConfig {
  return ROUTING_TABLE[type] ?? { toast: false, notificationCenter: true, persist: true };
}

/**
 * Checks if a notification type should show a toast by default.
 *
 * @param type - The notification type
 * @returns true if the type shows toast by default
 */
export function shouldShowToastByDefault(type: NotificationType): boolean {
  return ROUTING_TABLE[type]?.toast ?? false;
}

/**
 * Checks if a notification type should appear in notification center by default.
 *
 * @param type - The notification type
 * @returns true if the type appears in notification center by default
 */
export function shouldShowInCenterByDefault(type: NotificationType): boolean {
  return ROUTING_TABLE[type]?.notificationCenter ?? true;
}
