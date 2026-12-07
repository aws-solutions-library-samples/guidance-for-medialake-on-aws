/**
 * Notification Query Hooks
 *
 * React Query hooks for fetching notification data.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { notificationKeys } from './keys';
import { notificationApi } from './client';
import type { NotificationFilters } from '../types';

/**
 * Hook to fetch notifications with optional filters.
 *
 * @param filters - Optional filters for the query
 * @returns Query result with notifications
 *
 * @example
 * ```tsx
 * const { data, isLoading } = useNotifications({ read: false });
 * ```
 */
export function useNotifications(filters: NotificationFilters = {}) {
  return useQuery({
    queryKey: notificationKeys.list(filters),
    queryFn: () => notificationApi.list(filters),
    staleTime: 1000 * 60, // 1 minute
  });
}

/** Notifications per page in the notification center. */
export const NOTIFICATION_PAGE_SIZE = 100;

/**
 * Hook to fetch notifications a page at a time (cursor pagination). The first
 * page loads on mount; `fetchNextPage` loads the next NOTIFICATION_PAGE_SIZE.
 *
 * @example
 * ```tsx
 * const { data, hasNextPage, fetchNextPage } = useInfiniteNotifications();
 * const items = data?.pages.flatMap((p) => p.data.items) ?? [];
 * ```
 */
export function useInfiniteNotifications(
  filters: Omit<NotificationFilters, 'cursor' | 'pageSize'> = {}
) {
  return useInfiniteQuery({
    queryKey: notificationKeys.infiniteList(filters),
    queryFn: ({ pageParam }) =>
      notificationApi.list({
        ...filters,
        pageSize: NOTIFICATION_PAGE_SIZE,
        ...(pageParam ? { cursor: pageParam } : {}),
      }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) =>
      last.data.pagination?.hasMore && last.data.pagination.nextCursor
        ? last.data.pagination.nextCursor
        : undefined,
    staleTime: 1000 * 60, // 1 minute
  });
}

/**
 * Hook to fetch unread notification count.
 *
 * Configured with:
 * - 30-second stale time for freshness
 * - 60-second polling interval as fallback for WebSocket
 *
 * @returns Query result with unread count
 *
 * @example
 * ```tsx
 * const { data } = useUnreadCount();
 * const count = data?.count ?? 0;
 * ```
 */
export function useUnreadCount() {
  return useQuery({
    queryKey: notificationKeys.unreadCount(),
    queryFn: () => notificationApi.getUnreadCount(),
    staleTime: 1000 * 30, // 30 seconds
    refetchInterval: 1000 * 60, // Fallback polling every minute
  });
}

/**
 * Hook to fetch user notification preferences.
 *
 * @returns Query result with preferences
 *
 * @example
 * ```tsx
 * const { data: preferences } = useNotificationPreferences();
 * ```
 */
export function useNotificationPreferences() {
  return useQuery({
    queryKey: notificationKeys.preferences(),
    queryFn: () => notificationApi.getPreferences(),
    staleTime: 1000 * 60 * 5, // 5 minutes
  });
}

/**
 * Hook to fetch notification-center summary counts (severity tab filters).
 * Short stale time + fallback polling so the tab counts stay fresh.
 */
export function useNotificationSummary() {
  return useQuery({
    queryKey: notificationKeys.summary(),
    queryFn: () => notificationApi.getSummary(),
    staleTime: 1000 * 30,
    refetchInterval: 1000 * 60,
  });
}
