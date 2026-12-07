/**
 * NotificationActions — inline action buttons for a notification.
 *
 * Renders the structured `actions[]` (Retry / View / View Details), colored by
 * kind per the mockup: Retry red, navigate blue (View) or green with an
 * external-link icon (View Details). Falls back to a single derived "View" when
 * a notification carries no structured actions but has an actionUrl.
 *
 * - navigate → onNavigate(url) (marks read + closes the panel upstream)
 * - dismiss  → useDismissNotification
 */

import { clsx } from 'clsx';
import { Eye, ExternalLink, Download } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { Notification, NotificationAction } from '../types';
import { useDismissNotification } from '../api/mutations';

interface NotificationActionsProps {
  notification: Notification;
  onNavigate?: (url: string) => void;
  /** Called after a navigate action so the parent can mark-read/close. */
  onBeforeNavigate?: () => void;
}

/** Derive a single View action from actionUrl when no structured actions exist. */
function effectiveActions(n: Notification): NotificationAction[] {
  if (n.actions && n.actions.length > 0) return n.actions;
  if (n.actionUrl) {
    return [{ id: 'view', label: 'View', kind: 'navigate', url: n.actionUrl }];
  }
  return [];
}

export function NotificationActions({
  notification,
  onNavigate,
  onBeforeNavigate,
}: NotificationActionsProps) {
  const { t } = useI18n(['notifications', 'common']);
  const dismiss = useDismissNotification();

  const actions = effectiveActions(notification);
  if (actions.length === 0) return null;

  return (
    <div className="mt-2 flex flex-wrap items-center gap-3">
      {actions.map((action) => {
        // "View Details" (a navigate labeled as details) reads green + external
        // icon per the mockup; a plain navigate ("View") reads blue with an eye.
        const isDetails = /detail/i.test(String(action.label));
        // A ready download's Download action starts the file, so it shows a download icon.
        const isDownload = action.id === 'download';

        if (action.kind === 'dismiss') {
          return (
            <button
              key={action.id}
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                dismiss.mutate(notification.notificationId);
              }}
              className="text-xs font-medium text-text-secondary hover:text-text hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded"
            >
              {action.label || t('ACTIONS.DISMISS')}
            </button>
          );
        }

        // navigate
        return (
          <button
            key={action.id}
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onBeforeNavigate?.();
              if (action.url) onNavigate?.(action.url);
            }}
            className={clsx(
              'inline-flex items-center gap-1 text-xs font-medium hover:underline',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded',
              isDetails ? 'text-[var(--dt-status-success-text)]' : 'text-[var(--color-primary)]'
            )}
          >
            {isDownload ? (
              <Download className="h-3.5 w-3.5" />
            ) : isDetails ? (
              <ExternalLink className="h-3.5 w-3.5" />
            ) : (
              <Eye className="h-3.5 w-3.5" />
            )}
            {action.label || t('ACTIONS.VIEW')}
          </button>
        );
      })}
    </div>
  );
}
