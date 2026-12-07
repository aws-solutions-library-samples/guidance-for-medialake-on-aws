/**
 * NotificationGroupItem — a collapsed group of related notifications.
 *
 * Renders a group row: `×N` count chip, severity icon, latest title,
 * "Last … • First …" timestamps, optional inline action, and a chevron that
 * expands to the individual occurrences (each with its own timestamp + dismiss).
 * A "View all N notifications" footer links to the full center. Groups of size
 * 1 delegate to NotificationItem so singletons look unchanged.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, CheckCircle, XCircle, AlertTriangle, Info, X } from 'lucide-react';
import type { NotificationSeverity } from '../types';
import type { NotificationGroup } from '../utils/grouping';
import { useDismissNotification, useMarkAsRead } from '../api/mutations';
import { useI18n } from '@/i18n';
import { NotificationItem } from './NotificationItem';
import { NotificationActions } from './NotificationActions';

const SEVERITY_ICON: Record<NotificationSeverity, React.ElementType> = {
  critical: XCircle,
  warning: AlertTriangle,
  success: CheckCircle,
  info: Info,
};

const SEVERITY_COLOR: Record<NotificationSeverity, string> = {
  critical: 'text-[var(--dt-status-error-text)]',
  warning: 'text-[var(--dt-status-warning-text)]',
  success: 'text-[var(--dt-status-success-text)]',
  info: 'text-[var(--dt-status-info-text)]',
};

function relTime(ts: string): string {
  const diff = Date.now() - new Date(ts).getTime();
  const m = Math.floor(diff / 60000);
  const h = Math.floor(diff / 3600000);
  const d = Math.floor(diff / 86400000);
  if (m < 1) return 'just now';
  if (m < 60) return `${m}m ago`;
  if (h < 24) return `${h}h ago`;
  return `${d}d ago`;
}

interface NotificationGroupItemProps {
  group: NotificationGroup;
  onNavigate?: (url: string) => void;
}

export function NotificationGroupItem({ group, onNavigate }: NotificationGroupItemProps) {
  const { t } = useI18n(['notifications', 'common']);
  const [expanded, setExpanded] = useState(false);
  const dismiss = useDismissNotification();
  const markAsRead = useMarkAsRead();

  // Singleton → the existing single-row renderer, unchanged.
  if (group.count === 1) {
    return <NotificationItem notification={group.latest} onNavigate={onNavigate} />;
  }

  const severity: NotificationSeverity = group.latest.severity ?? 'info';
  const Icon = SEVERITY_ICON[severity];
  const hasUnread = group.unreadCount > 0;

  return (
    <div
      className={clsx(
        'rounded-xl border transition-colors',
        'border-[var(--surface-border)]',
        hasUnread ? 'bg-primary/10' : 'bg-surface-variant'
      )}
    >
      {/* Collapsed header row */}
      <div className="group relative flex items-start gap-3 p-3">
        {/* ×N count chip */}
        <div className="shrink-0 mt-0.5 flex h-6 min-w-[28px] items-center justify-center rounded-md bg-[var(--surface-raised-bg)] px-1 text-xs font-semibold text-text-secondary">
          ×{group.count}
        </div>
        <div className={clsx('shrink-0 mt-0.5', SEVERITY_COLOR[severity])}>
          <Icon className="h-5 w-5" />
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex items-start justify-between gap-2">
            <h4
              className={clsx(
                'text-sm font-medium truncate',
                hasUnread ? 'text-text' : 'text-text-secondary'
              )}
            >
              {group.latest.title}
            </h4>
            {hasUnread && (
              <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-primary" aria-hidden />
            )}
          </div>

          <div className="mt-1 flex items-center justify-between gap-2">
            <span className="text-[10px] text-text-secondary/70">
              {t('GROUP.LAST_FIRST', {
                last: relTime(group.lastAt),
                first: relTime(group.firstAt),
              })}
            </span>
            <div className="flex items-center gap-2">
              <NotificationActions
                notification={group.latest}
                onNavigate={onNavigate}
                onBeforeNavigate={() => {
                  if (!group.latest.read) markAsRead.mutate(group.latest.notificationId);
                }}
              />
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  // Dismiss every occurrence under this aggregate.
                  group.items.forEach((n) => dismiss.mutate(n.notificationId));
                }}
                aria-label={t('GROUP.DISMISS_ALL', { count: group.count })}
                title={t('GROUP.DISMISS_ALL', { count: group.count })}
                className="rounded-md p-1 text-text-secondary hover:bg-[var(--surface-bg-hover)] hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                <X className="h-4 w-4" />
              </button>
              <button
                onClick={() => setExpanded((v) => !v)}
                aria-expanded={expanded}
                aria-label={expanded ? t('GROUP.COLLAPSE') : t('GROUP.EXPAND')}
                className="rounded-md p-1 text-text-secondary hover:bg-[var(--surface-bg-hover)] hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                <ChevronDown
                  className={clsx('h-4 w-4 transition-transform', expanded && 'rotate-180')}
                />
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* Expanded occurrences */}
      {expanded && (
        <div className="border-t border-[var(--surface-border)] px-3 pb-2">
          <ul role="list" className="divide-y divide-[var(--surface-border)]">
            {group.items.slice(0, 5).map((n) => (
              <li key={n.notificationId} className="flex items-center justify-between gap-2 py-2">
                <div className="min-w-0">
                  <p className="truncate text-sm text-text">{n.title}</p>
                  <p className="text-[10px] text-text-secondary/70">{relTime(n.createdAt)}</p>
                </div>
                <button
                  onClick={() => dismiss.mutate(n.notificationId)}
                  aria-label={t('ACTIONS.DISMISS')}
                  className="shrink-0 rounded-md p-1 text-text-secondary hover:bg-[var(--surface-bg-hover)] hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                >
                  <X className="h-4 w-4" />
                </button>
              </li>
            ))}
          </ul>
          {group.count > 5 && onNavigate && (
            <button
              onClick={() => onNavigate('/notifications')}
              className="mt-1 w-full py-1.5 text-center text-xs font-medium text-primary hover:underline"
            >
              {t('GROUP.VIEW_ALL', { count: group.count })}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
