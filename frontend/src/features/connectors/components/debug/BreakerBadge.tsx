/**
 * BreakerBadge — the Asset Service circuit-breaker state header.
 *
 * Renders closed / half-open / open + N waiting, so an operator sees at a glance that replays
 * are paused because the breaker is protecting a struggling Asset Service.
 */

import { clsx } from 'clsx';
import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { BreakerState } from '../../types';
import { breakerTone, type BreakerTone } from './tone';

const TONE_CLASSES: Record<BreakerTone, string> = {
  success: 'bg-status-success-bg text-status-success-text',
  warning: 'bg-status-warning-bg text-status-warning-text',
  danger: 'bg-status-error-bg text-status-error-text',
};

export interface BreakerBadgeProps {
  breaker: BreakerState;
  className?: string;
}

export function BreakerBadge({ breaker, className }: BreakerBadgeProps) {
  const { t } = useI18n(['settings']);
  const tone = breakerTone(breaker.state);
  const showWaiting = breaker.state === 'open' && breaker.waiting > 0;
  return (
    <Badge
      className={clsx('px-2 whitespace-nowrap', TONE_CLASSES[tone], className)}
      data-tone={tone}
    >
      <span className="mr-1 font-medium">{t('CONNECTORS.DEBUG.BREAKER.LABEL')}</span>
      {t(`CONNECTORS.DEBUG.BREAKER.STATE.${breaker.state.toUpperCase()}`, {
        defaultValue: breaker.state,
      })}
      {showWaiting ? (
        <span className="ml-1">
          + {breaker.waiting} {t('CONNECTORS.DEBUG.BREAKER.WAITING')}
        </span>
      ) : null}
    </Badge>
  );
}
