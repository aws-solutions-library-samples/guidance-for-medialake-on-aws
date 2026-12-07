/**
 * RotationBadge
 *
 * Shows how long until an integration's next scheduled rotation.
 *
 * The backend has shipped a rotation-reminder worker since the service launched —
 * it computes `nextRotationAt` and fires reminders at 14/7/3/1 days — but nothing
 * surfaced it, so a credential could expire with the console showing "Active" and
 * healthy right up to the failure.
 *
 * Renders nothing when rotation is disabled: an unscheduled credential has no
 * deadline, and a permanent "no rotation" chip would be noise on every row.
 */

import { useI18n } from '@/i18n';
import { Badge } from '@/shared/components/ui/primitives';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';
import type { Integration } from '../types';

/** Day thresholds mirroring the worker's reminder schedule. */
const URGENT_DAYS = 3;
const SOON_DAYS = 14;

export function daysUntil(iso: string, now: Date = new Date()): number {
  const target = new Date(iso).getTime();
  if (Number.isNaN(target)) return Number.NaN;
  return Math.ceil((target - now.getTime()) / 86_400_000);
}

export function rotationVariant(days: number): BadgeVariant {
  if (days <= 0) return 'danger';
  if (days <= URGENT_DAYS) return 'danger';
  if (days <= SOON_DAYS) return 'warning';
  return 'default';
}

export function RotationBadge({ integration, now }: { integration: Integration; now?: Date }) {
  const { t } = useI18n('integrations');
  const config = integration.rotationConfig;

  if (!config?.enabled || !config.nextRotationAt) return null;

  const days = daysUntil(config.nextRotationAt, now);
  if (Number.isNaN(days)) return null;

  return (
    <Badge variant={rotationVariant(days)}>
      {days <= 0 ? t('ROTATION.OVERDUE') : t('ROTATION.DUE_IN_DAYS', { count: days })}
    </Badge>
  );
}
