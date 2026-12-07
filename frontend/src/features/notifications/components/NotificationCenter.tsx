/**
 * NotificationCenter Component
 *
 * Slide-out panel displaying the notification list with filters and actions.
 */

import { clsx } from 'clsx';
import { Loader2, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { SlidePanel } from '@/shared/components/SlidePanel';
import {
  useIsPanelOpen,
  useNotificationFilter,
  useNotificationUIActions,
  usePendingClear,
} from '../store';
import { useInfiniteNotifications, useUnreadCount } from '../api/queries';
import { useClearAllWithUndo } from '../api/mutations';
import { NotificationList } from './NotificationList';
import { NotificationFilters } from './NotificationFilters';

interface NotificationCenterProps {
  /** Callback when a notification is clicked for navigation */
  onNavigate?: (url: string) => void;
}

/**
 * NotificationCenter - Main notification panel.
 *
 * Features:
 * - Slide-out panel from right side
 * - Surface styling (dark/light themes)
 * - Header with title and "Mark all read" button
 * - Filter tabs (All, Unread, by Type)
 * - Virtualized notification list
 * - Keyboard: focus moves into the panel on open; Escape or tabbing out closes it
 *   and returns focus to the bell
 *
 * @example
 * ```tsx
 * <NotificationCenter onNavigate={(url) => router.navigate(url)} />
 * ```
 */
export function NotificationCenter({ onNavigate }: NotificationCenterProps) {
  const { t } = useI18n(['notifications', 'common']);
  const isPanelOpen = useIsPanelOpen();
  const currentFilter = useNotificationFilter();
  const { closePanel } = useNotificationUIActions();
  const { data: unreadData } = useUnreadCount();
  const pendingClear = usePendingClear();
  const clearAll = useClearAllWithUndo({
    cleared: (count) => t('MESSAGES.CLEARED', { count }),
    undo: t('ACTIONS.UNDO'),
  });

  // Fetch the notification list (unfiltered) a page of NOTIFICATION_PAGE_SIZE at
  // a time and apply the severity tab filter client-side — the tabs are a
  // severity dimension and grouping (below) works over every loaded page, so a
  // group gathers its occurrences across pages as the user loads more.
  const { data, isLoading, hasNextPage, fetchNextPage, isFetchingNextPage } =
    useInfiniteNotifications();
  const loaded = data?.pages.flatMap((page) => page.data.items) ?? [];
  // While a Clear All can be undone, hide what it covers; anything newer stays.
  const allNotifications = loaded.filter(
    (n) => !pendingClear || (n.timestamp ?? n.createdAt) > pendingClear.through
  );
  const notifications =
    currentFilter === 'all'
      ? allNotifications
      : allNotifications.filter((n) => (n.severity ?? 'info') === currentFilter);
  const unreadCount = Math.max(0, (unreadData?.count ?? 0) - (pendingClear?.hiddenUnread ?? 0));
  const hasNotifications = allNotifications.length > 0;

  const handleClearAll = () => clearAll.clear(allNotifications);

  // Compact single-line header: title on the left, "Clear All" text button on
  // the right (the panel renders the close X to the right of this).
  const headerContent = (
    <div className="flex items-center gap-3">
      <h3 className="text-lg font-semibold text-text truncate">{t('PANEL.TITLE')}</h3>
      {unreadCount > 0 && (
        <span
          className="shrink-0 min-w-[20px] h-5 px-1.5 flex items-center justify-center rounded-full text-[11px] font-semibold bg-primary/15 text-primary"
          aria-hidden="true"
        >
          {unreadCount}
        </span>
      )}
    </div>
  );

  const headerActions = hasNotifications ? (
    <button
      type="button"
      onClick={handleClearAll}
      disabled={clearAll.isPending}
      className={clsx(
        'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium',
        'text-text-secondary hover:text-text transition-colors',
        'hover:bg-[var(--surface-bg-hover)]',
        'disabled:opacity-50 disabled:cursor-not-allowed',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
      )}
      aria-label={t('ACTIONS.CLEAR_ALL')}
    >
      {clearAll.isPending ? (
        <Loader2 className="w-3.5 h-3.5 animate-spin" />
      ) : (
        <Trash2 className="w-3.5 h-3.5" />
      )}
      {t('ACTIONS.CLEAR_ALL')}
    </button>
  ) : null;

  return (
    <SlidePanel
      isOpen={isPanelOpen}
      onClose={closePanel}
      title={t('PANEL.TITLE')}
      headerContent={headerContent}
      headerActions={headerActions}
      headerClassName="py-2.5"
      closeButtonClassName={clsx(
        // Bare icon (no box) that turns primary + glows on hover, matching the
        // top-bar icons' hover language.
        'w-7 h-7 flex items-center justify-center rounded-lg cursor-pointer transition-all duration-300',
        'text-text-secondary hover:text-primary hover:[filter:drop-shadow(0_0_6px_var(--color-primary))]',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
      )}
      initialWidth={380}
      minWidth={320}
      maxWidth={480}
      zIndex={45}
      fitContent
      // Drawn over the page: tabbing out closes it rather than moving focus onto
      // content it covers. Escape closes it too; either way focus returns to the bell.
      closeOnFocusOut
      ariaLabel={t('PANEL.TITLE')}
    >
      <div className="flex flex-col">
        {/* Filters */}
        <div className={clsx('px-4 py-3 border-b', 'border-border')}>
          <NotificationFilters />
        </div>

        {/* Notification list — natural height so the panel fits content; the
            panel's own max-height + scroll handles long lists. */}
        <div className="min-h-0">
          <NotificationList
            notifications={notifications}
            isLoading={isLoading}
            onNavigate={(url) => {
              closePanel();
              onNavigate?.(url);
            }}
          />
          {hasNextPage && !isLoading && (
            <div className="flex justify-center px-4 py-3 border-t border-border">
              <button
                type="button"
                onClick={() => void fetchNextPage()}
                disabled={isFetchingNextPage}
                className={clsx(
                  'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium',
                  'text-text-secondary hover:text-text transition-colors',
                  'hover:bg-[var(--surface-bg-hover)]',
                  'disabled:opacity-50 disabled:cursor-not-allowed',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                )}
              >
                {isFetchingNextPage && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                {isFetchingNextPage
                  ? t('common:ACTIONS.LOADING_MORE')
                  : t('common:ACTIONS.LOAD_MORE')}
              </button>
            </div>
          )}
        </div>
      </div>
    </SlidePanel>
  );
}
