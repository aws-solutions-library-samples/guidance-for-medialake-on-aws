/**
 * NotInStoreBadge — the store has deleted all of a live-source asset's media.
 *
 * Shown beside the liveness badge on the asset cards. The asset and its analysis
 * results stay; only the media is gone, so it can no longer be played.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

export interface NotInStoreBadgeProps {
  size?: 'xs' | 'sm';
  className?: string;
}

export function NotInStoreBadge({ size = 'sm', className }: NotInStoreBadgeProps) {
  const { t } = useI18n(['common']);
  return (
    <span
      className={clsx(
        'inline-flex items-center rounded-md font-semibold uppercase tracking-wide',
        'bg-status-neutral-bg text-status-neutral-text',
        size === 'xs' ? 'px-1.5 py-0.5 text-[10px]' : 'px-2 py-0.5 text-xs',
        className
      )}
      data-testid="not-in-store-badge"
    >
      {t('common:LIVE.NOT_IN_STORE_BADGE')}
    </span>
  );
}
