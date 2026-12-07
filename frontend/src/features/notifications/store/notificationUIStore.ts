/**
 * Notification UI Store
 *
 * Zustand store for managing notification UI state including
 * panel visibility and filter settings.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import type { NotificationSeverity } from '../types';

/**
 * Filter type for the notification center severity tabs.
 * - 'all': every notification
 * - NotificationSeverity: only that severity (critical|warning|success|info)
 */
export type FilterType = 'all' | NotificationSeverity;

/**
 * Notification UI actions.
 */
interface NotificationUIActions {
  /** Open the notification panel */
  openPanel: () => void;
  /** Close the notification panel */
  closePanel: () => void;
  /** Toggle the notification panel */
  togglePanel: () => void;
  /** Set the current filter */
  setFilter: (filter: FilterType) => void;
  /** Reset filter to default */
  resetFilter: () => void;
  /** Hide everything at or before `through` while a Clear All can still be undone. */
  beginClear: (pending: PendingClear) => void;
  /** End the undo window (undone, or committed and reconciled). */
  endClear: () => void;
}

/**
 * A Clear All the user can still undo. The panel hides what it covers and the
 * badge discounts its unread items; nothing is deleted until the window closes.
 */
export interface PendingClear {
  /** Newest timestamp the user saw; the commit clears only up to here. */
  through: string;
  /** Unread notifications the clear covers, discounted from the badge meanwhile. */
  hiddenUnread: number;
}

/**
 * Notification UI state.
 */
interface NotificationUIState {
  /** Whether the notification panel is open */
  isPanelOpen: boolean;
  /** Current filter applied to notification list */
  filter: FilterType;
  /** A Clear All inside its undo window, or null. */
  pendingClear: PendingClear | null;
  /** Actions namespace */
  actions: NotificationUIActions;
}

/**
 * Internal Zustand store (not exported directly).
 */
const useNotificationUIStoreInternal = create<NotificationUIState>()(
  subscribeWithSelector((set) => ({
    isPanelOpen: false,
    filter: 'all',
    pendingClear: null,

    actions: {
      openPanel: () => set({ isPanelOpen: true }),
      closePanel: () => set({ isPanelOpen: false }),
      togglePanel: () => set((state) => ({ isPanelOpen: !state.isPanelOpen })),
      setFilter: (filter) => set({ filter }),
      resetFilter: () => set({ filter: 'all' }),
      beginClear: (pendingClear) => set({ pendingClear }),
      endClear: () => set({ pendingClear: null }),
    },
  }))
);

// PUBLIC API - Atomic Selectors

/**
 * Hook to get whether the notification panel is open.
 */
export const useIsPanelOpen = () => useNotificationUIStoreInternal((state) => state.isPanelOpen);

/**
 * Hook to get the current notification filter.
 */
export const useNotificationFilter = () => useNotificationUIStoreInternal((state) => state.filter);

/** The Clear All waiting out its undo window, or null. */
export const usePendingClear = () => useNotificationUIStoreInternal((state) => state.pendingClear);

/**
 * Hook to get notification UI actions.
 */
export const useNotificationUIActions = () =>
  useNotificationUIStoreInternal((state) => state.actions);

/**
 * Notification UI actions for non-React callers (the realtime toast presenter
 * opens the center from a toast action). Actions are stable, so reading them
 * once from the store is safe.
 */
export const getNotificationUIActions = (): NotificationUIActions =>
  useNotificationUIStoreInternal.getState().actions;
