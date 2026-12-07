/**
 * NotificationList — grouped list of notifications with loading/empty states.
 *
 * Related notifications are collapsed into groups (×N) via groupNotifications,
 * then rendered as NotificationGroupItem rows (which expand to occurrences).
 * Grouping shortens the list enough that virtualization isn't needed, and
 * expandable groups have variable height that a fixed-size virtualizer would
 * estimate poorly.
 */

import { Bell, Loader2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { Notification } from '../types';
import { groupNotifications } from '../utils/grouping';
import { NotificationGroupItem } from './NotificationGroupItem';

interface NotificationListProps {
  /** Array of notifications to display (newest-first, already severity-filtered). */
  notifications: Notification[];
  /** Whether the list is loading. */
  isLoading?: boolean;
  /** Callback when a notification/group action navigates. */
  onNavigate?: (url: string) => void;
}

/**
 * NotificationList - grouped notification list.
 */
export function NotificationList({
  notifications,
  isLoading = false,
  onNavigate,
}: NotificationListProps) {
  const { t } = useI18n(['notifications', 'common']);

  if (isLoading && notifications.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-8 text-text-secondary">
        <Loader2 className="w-8 h-8 animate-spin mb-3" />
        <p className="text-sm">{t('LOADING.NOTIFICATIONS')}</p>
      </div>
    );
  }

  if (notifications.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-8 px-4 text-text-secondary">
        <Bell className="w-10 h-10 mb-2 opacity-50" />
        <h4 className="text-base font-medium mb-1">{t('EMPTY.TITLE')}</h4>
        <p className="text-sm text-center opacity-70">{t('EMPTY.DESCRIPTION')}</p>
      </div>
    );
  }

  const groups = groupNotifications(notifications);

  return (
    <div className="space-y-2 p-2" role="list" aria-label={t('ACCESSIBILITY.NOTIFICATION_LIST')}>
      {groups.map((group) => (
        <div key={group.key} role="listitem">
          <NotificationGroupItem group={group} onNavigate={onNavigate} />
        </div>
      ))}
    </div>
  );
}
