/**
 * Notification Query Keys
 *
 * Centralized query key factory for React Query.
 * Follows hierarchical key pattern for efficient cache invalidation.
 */

import type { NotificationFilters } from '../types';

/**
 * Query key factory for notification-related queries.
 *
 * @example
 * ```ts
 * // Invalidate all notification queries
 * queryClient.invalidateQueries({ queryKey: notificationKeys.all });
 *
 * // Invalidate all list queries
 * queryClient.invalidateQueries({ queryKey: notificationKeys.lists() });
 *
 * // Invalidate specific filtered list
 * queryClient.invalidateQueries({ queryKey: notificationKeys.list({ read: false }) });
 * ```
 */
export const notificationKeys = {
  /** Root key for all notification queries */
  all: ['notifications'] as const,

  /** Key for all list queries */
  lists: () => [...notificationKeys.all, 'list'] as const,

  /** Key for a specific filtered list */
  list: (filters: NotificationFilters) => [...notificationKeys.lists(), filters] as const,

  /**
   * Key for a paged (infinite) list. Nested under `lists()` so list
   * invalidation and the optimistic list updates reach it too.
   */
  infiniteList: (filters: NotificationFilters) =>
    [...notificationKeys.lists(), 'infinite', filters] as const,

  /** Key for unread count query */
  unreadCount: () => [...notificationKeys.all, 'unread-count'] as const,

  /** Key for the summary (tab counts) query */
  summary: () => [...notificationKeys.all, 'summary'] as const,

  /** Key for user preferences query */
  preferences: () => [...notificationKeys.all, 'preferences'] as const,

  /** Key for a single notification detail */
  detail: (id: string) => [...notificationKeys.all, 'detail', id] as const,
};
