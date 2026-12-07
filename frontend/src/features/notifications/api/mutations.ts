/**
 * Notification Mutation Hooks
 *
 * React Query mutation hooks for notification actions.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { notificationKeys } from './keys';
import { notificationApi } from './client';
import { toast } from '@/shared/toast';
import type { Notification, NotificationPreferences } from '../types';
import { useNotificationUIActions } from '../store';
import { ApiError } from '@/shared/api/errors';
import { transformListCache } from '@/shared/api/optimisticListCache';

/**
 * Apply `fn` to the notifications in every cached list, whatever its shape: the
 * single-page `ApiListResponse` or the notification center's paged
 * `InfiniteData`. Returns the snapshot for rollback.
 */
function updateNotificationLists(
  queryClient: ReturnType<typeof useQueryClient>,
  fn: (items: Notification[]) => Notification[]
) {
  const previousLists = queryClient.getQueriesData<unknown>({ queryKey: notificationKeys.lists() });
  queryClient.setQueriesData<unknown>({ queryKey: notificationKeys.lists() }, (old: unknown) =>
    transformListCache<Notification>(old, fn)
  );
  return previousLists;
}

/** Every notification held in a list-cache snapshot, across pages. */
function notificationsIn(lists: Array<[unknown, unknown]>): Notification[] {
  const found: Notification[] = [];
  for (const [, data] of lists) {
    transformListCache<Notification>(data, (items) => {
      found.push(...items);
      return items;
    });
  }
  return found;
}

/**
 * A 404 from mark-read or dismiss means the notification is no longer in the
 * caller's inbox (dismissed in another tab, or never theirs). That is not a
 * failure to report: keep the optimistic change and let the refetch reconcile.
 */
function isGone(error: unknown): boolean {
  return ApiError.isApiError(error) && error.status === 404;
}

/**
 * Hook to mark a single notification as read.
 *
 * Implements optimistic update:
 * - Immediately updates UI to show notification as read
 * - Decrements unread count
 * - Rolls back on error
 *
 * Mark As Read Decrements Count
 *
 * @example
 * ```tsx
 * const markAsRead = useMarkAsRead();
 * markAsRead.mutate(notificationId);
 * ```
 */
export function useMarkAsRead() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (notificationId: string) => notificationApi.markAsRead(notificationId),

    onMutate: async (notificationId) => {
      // Cancel outgoing refetches
      await queryClient.cancelQueries({ queryKey: notificationKeys.lists() });
      await queryClient.cancelQueries({ queryKey: notificationKeys.unreadCount() });

      const previousCount = queryClient.getQueryData<{ count: number }>(
        notificationKeys.unreadCount()
      );

      // Optimistic update: mark notification as read in all list caches
      const previousLists = updateNotificationLists(queryClient, (items) =>
        items.map((n) => (n.notificationId === notificationId ? { ...n, read: true } : n))
      );

      // Optimistic update: decrement unread count
      queryClient.setQueryData<{ count: number }>(notificationKeys.unreadCount(), (old) => ({
        count: Math.max(0, (old?.count ?? 1) - 1),
      }));

      return { previousLists, previousCount };
    },

    onError: (error, __, context) => {
      // Gone: the settled refetch drops it; rolling back would show it unread again.
      if (isGone(error)) return;
      // Rollback on error
      if (context?.previousLists) {
        context.previousLists.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
      if (context?.previousCount) {
        queryClient.setQueryData(notificationKeys.unreadCount(), context.previousCount);
      }
      toast.error('Failed to mark as read', { description: 'Please try again' });
    },

    onSettled: () => {
      // Reconcile ALL derived reads with the server — including the severity
      // tab counts (summary), which otherwise drift out of sync with the list.
      queryClient.invalidateQueries({ queryKey: notificationKeys.lists() });
      queryClient.invalidateQueries({ queryKey: notificationKeys.unreadCount() });
      queryClient.invalidateQueries({ queryKey: notificationKeys.summary() });
    },
  });
}

/**
 * Hook to mark all notifications as read.
 *
 * Implements optimistic update:
 * - Immediately marks all notifications as read
 * - Sets unread count to 0
 * - Rolls back on error
 *
 * @example
 * ```tsx
 * const markAllAsRead = useMarkAllAsRead();
 * markAllAsRead.mutate();
 * ```
 */
export function useMarkAllAsRead() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: () => notificationApi.markAllAsRead(),

    onMutate: async () => {
      // Cancel outgoing refetches
      await queryClient.cancelQueries({ queryKey: notificationKeys.lists() });
      await queryClient.cancelQueries({ queryKey: notificationKeys.unreadCount() });

      // Snapshot previous values
      const previousCount = queryClient.getQueryData<{ count: number }>(
        notificationKeys.unreadCount()
      );

      // Optimistic update: mark all as read
      const previousLists = updateNotificationLists(queryClient, (items) =>
        items.map((n) => ({ ...n, read: true }))
      );

      // Optimistic update: set count to 0
      queryClient.setQueryData<{ count: number }>(notificationKeys.unreadCount(), { count: 0 });

      return { previousLists, previousCount };
    },

    onError: (_, __, context) => {
      // Rollback on error
      if (context?.previousLists) {
        context.previousLists.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
      if (context?.previousCount) {
        queryClient.setQueryData(notificationKeys.unreadCount(), context.previousCount);
      }
      toast.error('Failed to mark all as read', { description: 'Please try again' });
    },

    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: notificationKeys.lists() });
      queryClient.invalidateQueries({ queryKey: notificationKeys.unreadCount() });
      queryClient.invalidateQueries({ queryKey: notificationKeys.summary() });
    },
  });
}

/**
 * Hook to dismiss/archive a notification.
 *
 * Dismiss Removes Notification
 *
 * @example
 * ```tsx
 * const dismiss = useDismissNotification();
 * dismiss.mutate(notificationId);
 * ```
 */
export function useDismissNotification() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (notificationId: string) => notificationApi.dismiss(notificationId),

    onMutate: async (notificationId) => {
      // Cancel outgoing refetches
      await queryClient.cancelQueries({ queryKey: notificationKeys.lists() });

      // Optimistic update: remove notification from all lists
      const previousLists = updateNotificationLists(queryClient, (items) =>
        items.filter((n) => n.notificationId !== notificationId)
      );

      // Find if the notification was unread
      const wasUnread = notificationsIn(previousLists).some(
        (n) => n.notificationId === notificationId && !n.read
      );

      // If it was unread, decrement count
      if (wasUnread) {
        queryClient.setQueryData<{ count: number }>(notificationKeys.unreadCount(), (old) => ({
          count: Math.max(0, (old?.count ?? 1) - 1),
        }));
      }

      return { previousLists, wasUnread };
    },

    onError: (error, __, context) => {
      // Already gone: the removal the user asked for is the true state.
      if (isGone(error)) return;
      // Rollback on error
      if (context?.previousLists) {
        context.previousLists.forEach(([queryKey, data]) => {
          queryClient.setQueryData(queryKey, data);
        });
      }
      toast.error('Failed to dismiss notification', { description: 'Please try again' });
    },

    onSettled: () => {
      // Dismiss removes a row → reconcile the list, the unread badge, AND the
      // severity tab counts so all three agree.
      queryClient.invalidateQueries({ queryKey: notificationKeys.lists() });
      queryClient.invalidateQueries({ queryKey: notificationKeys.unreadCount() });
      queryClient.invalidateQueries({ queryKey: notificationKeys.summary() });
    },
  });
}

/** How long Clear All can be undone. The toast pauses while hovered or focused. */
export const CLEAR_ALL_UNDO_MS = 6000;

const CLEAR_ALL_TOAST_ID = 'notifications:clear-all';

/**
 * Clear All with undo.
 *
 * The panel empties at once and a toast offers **Undo** for {@link CLEAR_ALL_UNDO_MS}.
 * Nothing is deleted until that toast closes without an undo; the delete is then
 * bounded by `through` (the newest notification the user saw), so anything that
 * arrived during the window survives. Leaving the page during the window deletes
 * nothing — the safe direction for an action that cannot be reversed afterwards.
 *
 * @example
 * ```tsx
 * const clearAll = useClearAllWithUndo();
 * clearAll.clear(notifications);
 * ```
 */
export function useClearAllWithUndo(labels: { cleared: (count: number) => string; undo: string }) {
  const queryClient = useQueryClient();
  const { beginClear, endClear } = useNotificationUIActions();

  const commit = useMutation({
    mutationFn: (through: string) => notificationApi.dismissAll(through),
    onError: () => {
      toast.error('Failed to clear notifications', { description: 'Please try again' });
    },
    onSettled: async () => {
      // Reconcile first, then lift the hiding, so cleared rows never flash back.
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: notificationKeys.lists() }),
        queryClient.invalidateQueries({ queryKey: notificationKeys.unreadCount() }),
        queryClient.invalidateQueries({ queryKey: notificationKeys.summary() }),
      ]);
      endClear();
    },
  });

  const clear = (notifications: Notification[]) => {
    if (notifications.length === 0) return;
    const through = notifications
      .map((n) => n.timestamp ?? n.createdAt)
      .filter(Boolean)
      .reduce((newest, ts) => (ts > newest ? ts : newest), '');
    if (!through) return;

    beginClear({ through, hiddenUnread: notifications.filter((n) => !n.read).length });
    let undone = false;
    toast.info(labels.cleared(notifications.length), {
      id: CLEAR_ALL_TOAST_ID,
      duration: CLEAR_ALL_UNDO_MS,
      showLifetimeProgress: true,
      action: {
        label: labels.undo,
        onClick: () => {
          undone = true;
          toast.dismiss(CLEAR_ALL_TOAST_ID);
        },
      },
      onClose: () => {
        if (undone) endClear();
        else commit.mutate(through);
      },
    });
  };

  return { clear, isPending: commit.isPending };
}

/**
 * Hook to update user notification preferences.
 *
 * @example
 * ```tsx
 * const updatePrefs = useUpdatePreferences();
 * updatePrefs.mutate({ realtimeEnabled: false });
 * ```
 */
export function useUpdatePreferences() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (preferences: Partial<NotificationPreferences>) =>
      notificationApi.updatePreferences(preferences),

    onSuccess: (data) => {
      queryClient.setQueryData(notificationKeys.preferences(), data);
    },

    onError: () => {
      toast.error('Failed to update preferences', { description: 'Please try again' });
    },
  });
}
