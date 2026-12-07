/**
 * LivenessBadge — Live or Stalled, for a live source whose media is still being recorded.
 *
 * One badge for every surface that shows a live-source asset (the connector's sources
 * list, the asset player, the asset cards). A complete source renders nothing: every
 * asset is assumed complete, so only a live one is marked. `liveness` is derived by the
 * assets service on read; this only renders it.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { Liveness } from './liveness';

type OpenLiveness = Exclude<Liveness, 'complete'>;

const TONE: Record<OpenLiveness, string> = {
  live: 'bg-danger/20 text-danger',
  stalled: 'bg-warning/20 text-warning',
};

const LABEL_KEY: Record<OpenLiveness, string> = {
  live: 'common:MEDIA.LIVENESS.LIVE',
  stalled: 'common:MEDIA.LIVENESS.STALLED',
};

export interface LivenessBadgeProps {
  liveness: Liveness;
  size?: 'xs' | 'sm';
  className?: string;
}

export function LivenessBadge({ liveness, size = 'sm', className }: LivenessBadgeProps) {
  const { t } = useI18n(['common']);
  if (liveness === 'complete') return null;
  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1 rounded-md font-semibold uppercase tracking-wide',
        size === 'xs' ? 'px-1.5 py-0.5 text-[10px]' : 'px-2 py-0.5 text-xs',
        TONE[liveness],
        className
      )}
      data-testid="liveness-badge"
      data-liveness={liveness}
    >
      <span
        aria-hidden="true"
        className={clsx(
          'inline-block h-1.5 w-1.5 rounded-full bg-current',
          liveness === 'live' && 'animate-pulse'
        )}
      />
      {t(LABEL_KEY[liveness])}
    </span>
  );
}
