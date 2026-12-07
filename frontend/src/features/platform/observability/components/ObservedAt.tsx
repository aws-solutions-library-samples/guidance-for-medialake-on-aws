/**
 * ObservedAt — when this answer was composed.
 *
 * There is no polling on this surface, so without this line a page left open
 * overnight looks exactly like one loaded a second ago. Every payload carries
 * `observedAt` for precisely this reason: staleness should be visible rather than
 * assumed, and "as of 3 hours ago" is the difference between a useful screen and a
 * misleading one during an incident.
 */

import { useI18n } from '@/i18n';
import { formatDateTime, formatRelativeTime, resolvedTimeZone } from '@/shared/utils/format';

export interface ObservedAtProps {
  at: string;
  className?: string;
  /**
   * Name the timezone the times on this page are in. Set on the page-level
   * instance, not on every panel: the note matters once per screen, and it matters
   * here because the AWS console deep links on the same screen open pinned to UTC —
   * an operator reading 14:02 locally and landing on a UTC axis needs to be told
   * the numbers moved.
   */
  showTimeZone?: boolean;
}

export function ObservedAt({ at, className, showTimeZone = false }: ObservedAtProps) {
  const { t } = useI18n('settings');
  const observed = new Date(at);
  const valid = !Number.isNaN(observed.getTime());
  const zone = showTimeZone ? resolvedTimeZone() : '';

  return (
    <p className={`mt-3 text-xs text-text-secondary ${className ?? ''}`}>
      {/* A machine-readable time alongside the human one; the visible text goes
          through the locale-aware formatters so the active UI language, not the
          browser default, decides how it reads. The relative phrase carries the
          staleness at a glance and the absolute time pins it down. */}
      {t('PLATFORM_OBSERVABILITY.OBSERVED_AT')}{' '}
      {valid ? (
        <time dateTime={observed.toISOString()}>
          {formatRelativeTime(observed)} · {formatDateTime(observed)}
        </time>
      ) : (
        <span>{at}</span>
      )}
      {zone && <span className="ml-2">{t('PLATFORM_OBSERVABILITY.TIMEZONE_NOTE', { zone })}</span>}
    </p>
  );
}
