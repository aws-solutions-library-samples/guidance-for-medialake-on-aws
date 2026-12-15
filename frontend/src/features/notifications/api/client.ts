/**
 * Notification API Client
 *
 * API client functions for notification CRUD operations.
 * Uses the unified API client for HTTP requests.
 * Falls back to mock data when USE_MOCK_NOTIFICATIONS is enabled.
 */

import { api, ApiError, isApiClientInitialized } from '@/shared/api';
import type { ApiListResponse } from '@/shared/api/types';
import { logger } from '@/utils/logger';
import { collectionDetailPath } from '@/features/collections/paths';
import type {
  Notification,
  NotificationFilters,
  NotificationPreferences,
  NotificationSummary,
  NotificationSeverity,
  UnreadCountResponse,
} from '../types';

// Mock data is OPT-IN (fail-closed): only when VITE_USE_MOCK_NOTIFICATIONS is
// explicitly "true". A prod build that leaves it unset therefore hits the real
// API instead of silently serving fake notifications.
const USE_MOCK_DATA = import.meta.env.VITE_USE_MOCK_NOTIFICATIONS === 'true';

/**
 * Mock notification data for development and demonstration.
 */
/** Module-level mock preferences so mock-mode reads reflect prior updates. */
let mockPreferences: NotificationPreferences = {
  disabledTypes: [],
  realtimeEnabled: true,
  toastEnabled: true,
  toastDisabledTypes: [],
  emailEnabled: false,
  pushEnabled: false,
};

let mockNotifications: Notification[] = [
  {
    notificationId: 'notif-001',
    type: 'job_completed',
    title: 'Export Complete',
    body: 'Your 4K video export "summer-vacation-2024.mp4" is ready for download.',
    read: false,
    priority: 'normal',
    actionUrl: '/assets/asset-001',
    createdAt: new Date(Date.now() - 1000 * 60 * 2).toISOString(), // 2 minutes ago
  },
  {
    notificationId: 'notif-002',
    type: 'comment_mention',
    title: 'You were mentioned',
    body: '@john.doe mentioned you in a comment on "mountain-landscape.jpg"',
    read: false,
    priority: 'high',
    actionUrl: '/assets/asset-002',
    createdAt: new Date(Date.now() - 1000 * 60 * 15).toISOString(), // 15 minutes ago
  },
  {
    notificationId: 'notif-003',
    type: 'approval_requested',
    title: 'Approval Required',
    body: 'Sarah needs your approval for the "Q4 Marketing Campaign" collection.',
    read: false,
    priority: 'high',
    actionUrl: collectionDetailPath('col-001'),
    createdAt: new Date(Date.now() - 1000 * 60 * 45).toISOString(), // 45 minutes ago
  },
  {
    notificationId: 'notif-004',
    type: 'asset_shared',
    title: 'Asset Shared',
    body: 'Mike shared "city-timelapse.mp4" with you.',
    read: false,
    priority: 'normal',
    actionUrl: '/assets/asset-004',
    createdAt: new Date(Date.now() - 1000 * 60 * 60 * 2).toISOString(), // 2 hours ago
  },
  {
    notificationId: 'notif-005',
    type: 'job_failed',
    title: 'Transcoding Failed',
    body: 'Failed to transcode "podcast-episode-42.mp3". Error: Unsupported codec.',
    read: true,
    priority: 'normal',
    actionUrl: '/jobs/job-005',
    createdAt: new Date(Date.now() - 1000 * 60 * 60 * 5).toISOString(), // 5 hours ago
  },
  {
    notificationId: 'notif-006',
    type: 'comment_added',
    title: 'New Comment',
    body: 'Lisa commented on "ocean-sunset.jpg": "Beautiful shot! Love the colors."',
    read: true,
    priority: 'low',
    actionUrl: '/assets/asset-005',
    createdAt: new Date(Date.now() - 1000 * 60 * 60 * 24).toISOString(), // 1 day ago
  },
  {
    notificationId: 'notif-007',
    type: 'approval_granted',
    title: 'Approval Granted',
    body: 'Your request for "Brand Assets 2024" has been approved by David.',
    read: true,
    priority: 'normal',
    actionUrl: collectionDetailPath('col-002'),
    createdAt: new Date(Date.now() - 1000 * 60 * 60 * 48).toISOString(), // 2 days ago
  },
  {
    notificationId: 'notif-008',
    type: 'system_announcement',
    title: 'Scheduled Maintenance',
    body: 'Media Lake will undergo maintenance on Sunday 2am-4am EST. Plan accordingly.',
    read: true,
    priority: 'normal',
    createdAt: new Date(Date.now() - 1000 * 60 * 60 * 72).toISOString(), // 3 days ago
  },
];

/**
 * Simulate network delay for mock responses.
 */
function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Check if we should use mock data
 * Uses mock if explicitly enabled OR if API client is not initialized
 */
function shouldUseMock(): boolean {
  return USE_MOCK_DATA || !isApiClientInitialized();
}

/**
 * Notification API client with all CRUD operations.
 * Uses unified API client for real requests, mock data for development.
 */
export const notificationApi = {
  /**
   * List notifications with optional filters.
   *
   * @param filters - Optional filters for the query
   * @returns Paginated list of notifications
   */
  async list(filters: NotificationFilters = {}): Promise<ApiListResponse<Notification>> {
    if (shouldUseMock()) {
      await delay(200); // Simulate network latency

      let filtered = [...mockNotifications];

      // Apply filters
      if (filters.read !== undefined) {
        filtered = filtered.filter((n) => n.read === filters.read);
      }
      if (filters.type) {
        filtered = filtered.filter((n) => n.type === filters.type);
      }

      // Sort by createdAt descending (newest first)
      filtered.sort((a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime());

      // Apply limit
      const limit = filters.pageSize ?? 50;
      filtered = filtered.slice(0, limit);

      return {
        data: {
          items: filtered,
          pagination: { nextCursor: null, hasMore: false, pageSize: limit },
        },
      };
    }

    try {
      const params = new URLSearchParams();

      if (filters.read !== undefined) {
        params.set('read', String(filters.read));
      }
      if (filters.type) {
        params.set('type', filters.type);
      }
      if (filters.pageSize) {
        params.set('pageSize', String(filters.pageSize));
      }
      if (filters.cursor) {
        params.set('cursor', filters.cursor);
      }

      const queryString = params.toString();
      const endpoint = `notifications${queryString ? `?${queryString}` : ''}`;

      const res = await api.get<ApiListResponse<Notification>>(endpoint);
      // The API stores the creation time under `timestamp`; the UI model uses
      // `createdAt` (display, sort, grouping). Map it so times render instead of
      // "NaN". Kept at this single seam rather than renaming the field app-wide.
      const items = (res.data.items ?? []).map((n) => {
        const ts = (n as { timestamp?: string }).timestamp;
        return n.createdAt ? n : { ...n, createdAt: ts ?? n.createdAt };
      });
      return { ...res, data: { ...res.data, items } };
    } catch (error) {
      logger.error('[NotificationApi] Failed to list notifications', {
        filters,
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },

  /**
   * Get the count of unread notifications.
   *
   * @returns Unread count
   */
  async getUnreadCount(): Promise<UnreadCountResponse> {
    if (shouldUseMock()) {
      await delay(100);
      const count = mockNotifications.filter((n) => !n.read).length;
      return { count };
    }

    try {
      // The REST API wraps success payloads as `{ data: {...}, meta: {...} }`
      // (json_response). Unwrap so the returned shape matches
      // UnreadCountResponse (`{ count }`) — otherwise `count` is nested under
      // `.data` and the bell reads `undefined` (badge silently shows 0 even
      // when the center lists unread notifications).
      const res = await api.get<{ data: UnreadCountResponse }>('notifications/unread-count');
      return res.data;
    } catch (error) {
      logger.error('[NotificationApi] Failed to get unread count', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },

  /**
   * Get notification-center summary counts (total/unread + per severity) for
   * the tab filters. Unwraps the { data } envelope.
   */
  async getSummary(): Promise<NotificationSummary> {
    if (shouldUseMock()) {
      await delay(100);
      const bySeverity: Record<NotificationSeverity, number> = {
        critical: 0,
        warning: 0,
        success: 0,
        info: 0,
      };
      const bySeverityUnread: Record<NotificationSeverity, number> = { ...bySeverity };
      for (const n of mockNotifications) {
        const s = (n.severity ?? 'info') as NotificationSeverity;
        bySeverity[s] += 1;
        if (!n.read) bySeverityUnread[s] += 1;
      }
      return {
        total: mockNotifications.length,
        unread: mockNotifications.filter((n) => !n.read).length,
        bySeverity,
        bySeverityUnread,
      };
    }

    try {
      const res = await api.get<{ data: NotificationSummary }>('notifications/summary');
      return res.data;
    } catch (error) {
      logger.error('[NotificationApi] Failed to get notification summary', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },
  async markAsRead(id: string): Promise<{ success: boolean }> {
    if (shouldUseMock()) {
      await delay(150);
      mockNotifications = mockNotifications.map((n) =>
        n.notificationId === id ? { ...n, read: true } : n
      );
      return { success: true };
    }

    try {
      return await api.patch<{ success: boolean }>(`notifications/${id}/read`);
    } catch (error) {
      logger.error('[NotificationApi] Failed to mark as read', {
        id,
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },

  /**
   * Mark all notifications as read.
   */
  async markAllAsRead(): Promise<{ success: boolean }> {
    if (shouldUseMock()) {
      await delay(200);
      mockNotifications = mockNotifications.map((n) => ({ ...n, read: true }));
      return { success: true };
    }

    try {
      return await api.patch<{ success: boolean }>('notifications/read-all');
    } catch (error) {
      logger.error('[NotificationApi] Failed to mark all as read', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },

  /**
   * Dismiss/archive a notification.
   *
   * @param id - Notification ID
   */
  async dismiss(id: string): Promise<{ success: boolean }> {
    if (shouldUseMock()) {
      await delay(150);
      mockNotifications = mockNotifications.filter((n) => n.notificationId !== id);
      return { success: true };
    }

    try {
      return await api.delete<{ success: boolean }>(`notifications/${id}`);
    } catch (error) {
      logger.error('[NotificationApi] Failed to dismiss notification', {
        id,
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },

  /**
   * Dismiss all notifications (Clear All).
   *
   * Clears every notification from the user's center. Honors the backend
   * NOTIFICATIONS_SOFT_DISMISS flag (hard delete by default; soft-dismiss when
   * enabled) — either way the list/unread-count exclude the cleared rows.
   *
   * @param through - Optional ISO timestamp: clear only notifications at or before it
   * @returns Success flag and the number of notifications dismissed
   */
  async dismissAll(through?: string): Promise<{ success: boolean; dismissed?: number }> {
    if (shouldUseMock()) {
      await delay(200);
      const kept = through
        ? mockNotifications.filter((n) => (n.timestamp ?? n.createdAt) > through)
        : [];
      const dismissed = mockNotifications.length - kept.length;
      mockNotifications = kept;
      return { success: true, dismissed };
    }

    try {
      // Backend wraps success payloads as { data, meta }; unwrap to the flat shape.
      // `through` bounds the clear to what the user saw, so a notification that
      // arrived during the undo window is kept.
      const res = await api.delete<{ data: { success: boolean; dismissed?: number } }>(
        through ? `notifications?through=${encodeURIComponent(through)}` : 'notifications'
      );
      return res.data;
    } catch (error) {
      logger.error('[NotificationApi] Failed to dismiss all notifications', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },

  /**
   * Get user notification preferences.
   *
   * @returns User preferences
   */
  async getPreferences(): Promise<NotificationPreferences> {
    if (shouldUseMock()) {
      await delay(100);
      return {
        ...mockPreferences,
        disabledTypes: [...mockPreferences.disabledTypes],
        toastDisabledTypes: [...mockPreferences.toastDisabledTypes],
      };
    }

    try {
      // The API wraps payloads in a { data, meta } envelope. Unwrap `.data`
      // like every sibling call (getUnreadCount, getSummary, dismiss, ...);
      // returning the raw envelope here left every preference field
      // (disabledTypes, toastDisabledTypes, ...) reading as `undefined`.
      const res = await api.get<{ data: NotificationPreferences }>('notifications/preferences');
      return res.data;
    } catch (error) {
      logger.error('[NotificationApi] Failed to get preferences', {
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },

  /**
   * Update user notification preferences.
   *
   * @param preferences - Updated preferences
   */
  async updatePreferences(
    preferences: Partial<NotificationPreferences>
  ): Promise<NotificationPreferences> {
    if (shouldUseMock()) {
      await delay(200);
      // Merge into module state so later getPreferences() reads reflect the
      // partial update. Copy array fields so a caller mutating the returned
      // arrays cannot corrupt module state.
      mockPreferences = {
        ...mockPreferences,
        ...preferences,
        disabledTypes: [...(preferences.disabledTypes ?? mockPreferences.disabledTypes)],
        toastDisabledTypes: [
          ...(preferences.toastDisabledTypes ?? mockPreferences.toastDisabledTypes),
        ],
      };
      return {
        ...mockPreferences,
        disabledTypes: [...mockPreferences.disabledTypes],
        toastDisabledTypes: [...mockPreferences.toastDisabledTypes],
      };
    }

    try {
      // Unwrap the { data, meta } envelope like the sibling calls (see
      // getPreferences); returning the raw envelope made the mutation's
      // response merge `undefined` over the cached preferences.
      const res = await api.patch<{ data: NotificationPreferences }>(
        'notifications/preferences',
        preferences
      );
      return res.data;
    } catch (error) {
      logger.error('[NotificationApi] Failed to update preferences', {
        preferences,
        error: ApiError.isApiError(error) ? error.toJSON() : String(error),
      });
      throw error;
    }
  },
};
