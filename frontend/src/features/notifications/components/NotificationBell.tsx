/**
 * NotificationBell Component
 *
 * Bell icon button that displays unread notification count and toggles
 * the notification center panel. Styled to match the other top-bar icon
 * buttons (Upload / AI Assistant / Asset Bin): a ghost Button wrapper with the
 * icon turning primary + glowing on hover, and staying primary + lit while the
 * panel is open.
 */

import { Bell } from 'lucide-react';
import { clsx } from 'clsx';
import { Button } from '@/shared/components/ui/primitives';
import { useUnreadCount } from '../api/queries';
import { useIsPanelOpen, useNotificationUIActions, usePendingClear } from '../store';

/** Match the other top-bar icon buttons' hit area. */
const iconButtonClasses = 'min-w-10 w-10 h-10 relative';

/**
 * Formats the unread count for display.
 *
 * Unread Badge Display
 *
 * @param count - The unread count
 * @returns Formatted string: exact count if ≤9, "9+" otherwise
 */
export function formatBadgeCount(count: number): string {
  if (count <= 0) return '';
  if (count <= 9) return String(count);
  return '9+';
}

/**
 * NotificationBell - Bell icon with unread count badge.
 *
 * Features:
 * - Matches the sibling top-bar icons (ghost Button, no box at rest)
 * - Primary color + blue glow on hover; stays lit while the panel is open
 * - Unread count badge (exact if ≤9, "9+" otherwise)
 * - Toggles the notification center; full keyboard + ARIA support
 */
export function NotificationBell() {
  const { data } = useUnreadCount();
  const isPanelOpen = useIsPanelOpen();
  const { togglePanel } = useNotificationUIActions();

  const pendingClear = usePendingClear();
  // A Clear All inside its undo window has not been sent yet; do not count what
  // it covers. Arrivals during the window still count.
  const unreadCount = Math.max(0, (data?.count ?? 0) - (pendingClear?.hiddenUnread ?? 0));
  const badgeText = formatBadgeCount(unreadCount);
  const hasUnread = unreadCount > 0;

  const ariaLabel = hasUnread ? `Notifications, ${unreadCount} unread` : 'Notifications';

  return (
    <Button
      onPress={togglePanel}
      variant="ghost"
      size="sm"
      className={iconButtonClasses}
      aria-label={ariaLabel}
      aria-expanded={isPanelOpen}
      aria-haspopup="dialog"
    >
      <Bell
        className={clsx(
          'w-5 h-5 transition-all duration-300',
          // Active (panel open): stay primary + glow. Otherwise: neutral with a
          // primary hover glow — the "primary menu" hover/active language.
          isPanelOpen
            ? 'text-primary [filter:drop-shadow(0_0_6px_var(--color-primary))]'
            : 'text-text-secondary hover:text-primary hover:[filter:drop-shadow(0_0_6px_var(--color-primary))]'
        )}
      />

      {/* Unread badge */}
      {hasUnread && (
        <span
          className={clsx(
            'absolute -top-1 -right-1',
            'min-w-[18px] h-[18px] px-1',
            'flex items-center justify-center',
            'rounded-full',
            'text-[10px] font-semibold text-text-on-primary',
            'bg-gradient-to-r from-danger to-[var(--color-danger-hover)]',
            'animate-pulse'
          )}
          aria-hidden="true"
        >
          {badgeText}
        </span>
      )}
    </Button>
  );
}
