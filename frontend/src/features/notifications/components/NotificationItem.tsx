/**
 * NotificationItem Component
 *
 * Individual notification item with icon, content, and actions.
 */

import { clsx } from 'clsx';
import {
  CheckCircle,
  XCircle,
  MessageSquare,
  AtSign,
  Clock,
  Share2,
  Megaphone,
  Layers,
  Loader2,
  X,
  Archive,
  FolderOpen,
  KeyRound,
  Workflow,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { formatDate } from '@/shared/utils';
import type { Notification, NotificationType } from '../types';
import { useMarkAsRead, useDismissNotification } from '../api/mutations';
import { NotificationActions } from './NotificationActions';

/**
 * Icon mapping for notification types.
 */
const NOTIFICATION_ICONS: Record<NotificationType, React.ElementType> = {
  job_started: Loader2,
  job_progress: Loader2,
  job_completed: CheckCircle,
  job_failed: XCircle,
  comment_added: MessageSquare,
  comment_mention: AtSign,
  approval_requested: Clock,
  approval_granted: CheckCircle,
  approval_rejected: XCircle,
  asset_shared: Share2,
  system_announcement: Megaphone,
  entity_view_superseded: Layers,
  download_restore_started: Archive,
  collection_granted: FolderOpen,
  integration_authorization_lost: KeyRound,
  pipeline_message: Workflow,
};

/**
 * Color classes for notification types.
 */
const NOTIFICATION_COLORS: Record<NotificationType, string> = {
  job_started: 'text-primary',
  job_progress: 'text-primary',
  job_completed: 'text-status-success-text',
  job_failed: 'text-status-error-text',
  comment_added: 'text-secondary',
  comment_mention: 'text-secondary',
  approval_requested: 'text-status-warning-text',
  approval_granted: 'text-status-success-text',
  approval_rejected: 'text-status-error-text',
  asset_shared: 'text-accent',
  system_announcement: 'text-primary',
  entity_view_superseded: 'text-status-warning-text',
  download_restore_started: 'text-status-warning-text',
  collection_granted: 'text-accent',
  integration_authorization_lost: 'text-status-warning-text',
  pipeline_message: 'text-primary',
};

/**
 * Formats a timestamp to relative time.
 */
function formatRelativeTime(timestamp: string): string {
  const date = new Date(timestamp);
  const now = Date.now();
  const diff = now - date.getTime();
  const minutes = Math.floor(diff / 60000);
  const hours = Math.floor(diff / 3600000);
  const days = Math.floor(diff / 86400000);

  if (minutes < 1) return 'Just now';
  if (minutes < 60) return `${minutes}m ago`;
  if (hours < 24) return `${hours}h ago`;
  if (days < 7) return `${days}d ago`;
  return formatDate(date);
}

interface NotificationItemProps {
  /** The notification to display */
  notification: Notification;
  /** Callback when notification is clicked (for navigation) */
  onNavigate?: (url: string) => void;
}

/**
 * NotificationItem - Single notification display with actions.
 *
 * Features:
 * - Type-specific icon and color
 * - Title, body preview, and relative timestamp
 * - Read/unread indicator
 * - Click to navigate (if actionUrl) and mark as read
 * - Dismiss button
 * - Full keyboard accessibility
 *
 * @example
 * ```tsx
 * <NotificationItem
 *   notification={notification}
 *   onNavigate={(url) => router.navigate(url)}
 * />
 * ```
 */
export function NotificationItem({ notification, onNavigate }: NotificationItemProps) {
  const { t } = useI18n(['common']);
  const markAsRead = useMarkAsRead();
  const dismiss = useDismissNotification();

  const Icon = NOTIFICATION_ICONS[notification.type] || Megaphone;
  const iconColor = NOTIFICATION_COLORS[notification.type] || 'text-text-secondary';

  const handleClick = () => {
    // Mark as read if unread
    if (!notification.read) {
      markAsRead.mutate(notification.notificationId);
    }

    // Navigate if actionUrl exists
    if (notification.actionUrl && onNavigate) {
      onNavigate(notification.actionUrl);
    }
  };

  const handleDismiss = (e: React.MouseEvent | React.KeyboardEvent) => {
    e.stopPropagation();
    dismiss.mutate(notification.notificationId);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      handleClick();
    }
    if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault();
      dismiss.mutate(notification.notificationId);
    }
  };

  const handleDismissKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      handleDismiss(e);
    }
  };

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={handleClick}
      onKeyDown={handleKeyDown}
      className={clsx(
        // Base styles
        'group relative p-3 rounded-xl transition-all duration-200 cursor-pointer',
        // Border
        'border border-[var(--surface-border)]',
        // Unread indicator. Read rows use surface-variant — the row sits
        // inside the glass SlidePanel, so surface-bg double-tinted it.
        !notification.read && 'bg-primary/10',
        notification.read && 'bg-surface-variant',
        // Hover
        'hover:bg-[var(--surface-bg-hover)] hover:border-[var(--surface-border-hover)]',
        // Focus visible
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset'
      )}
      aria-label={`${notification.title}. ${notification.read ? 'Read' : 'Unread'}. ${formatRelativeTime(notification.createdAt)}`}
    >
      <div className="flex gap-3">
        {/* Icon */}
        <div
          className={clsx(
            'shrink-0 w-9 h-9 rounded-lg flex items-center justify-center',
            // Raised tier — third translucent layer (panel > row > tile)
            // muddied on glass themes.
            'bg-[var(--surface-raised-bg)]'
          )}
        >
          <Icon className={clsx('w-5 h-5', iconColor)} />
        </div>

        {/* Content */}
        <div className="flex-1 min-w-0">
          <div className="flex items-start justify-between gap-2">
            <h4
              className={clsx(
                'text-sm font-medium truncate',
                !notification.read && 'text-text',
                notification.read && 'text-text-secondary'
              )}
            >
              {notification.title}
            </h4>

            {/* Unread dot */}
            {!notification.read && (
              <span
                className="shrink-0 w-2 h-2 rounded-full bg-primary mt-1.5"
                aria-hidden="true"
              />
            )}
          </div>

          {notification.body && (
            <p className="text-xs mt-0.5 line-clamp-2 text-text-secondary/70">
              {notification.body}
            </p>
          )}

          <span className="text-[10px] mt-1.5 block text-text-secondary/60">
            {formatRelativeTime(notification.createdAt)}
          </span>

          <NotificationActions
            notification={notification}
            onNavigate={onNavigate}
            onBeforeNavigate={() => {
              if (!notification.read) markAsRead.mutate(notification.notificationId);
            }}
          />
        </div>

        {/* Dismiss button */}
        <button
          onClick={handleDismiss}
          onKeyDown={handleDismissKeyDown}
          className={clsx(
            'shrink-0 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100',
            'p-1.5 rounded-lg transition-all duration-200',
            'hover:bg-[var(--surface-bg)]',
            'text-text-secondary hover:text-text',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:opacity-100'
          )}
          aria-label={t('ACCESSIBILITY.DISMISS_NOTIFICATION')}
        >
          <X className="w-4 h-4" />
        </button>
      </div>
    </div>
  );
}
