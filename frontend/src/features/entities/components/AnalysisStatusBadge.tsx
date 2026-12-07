/**
 * AnalysisStatusBadge — "Live, updating", "Final" or "Final, closed early" for an interview
 * analysed from a live source.
 *
 * One component for every surface the status shows on (the entity page header, entity cards
 * in the list, search and relationship sections, and relationship rows), so the wording and
 * colour cannot drift between them. Renders `null` for an entity with no status, so callers
 * mount it unconditionally.
 *
 * The force-close reason is the badge's native tooltip (`title`) and is also in the
 * accessible name: a card is itself a link, and a focusable tooltip trigger inside a link is
 * invalid markup, so a hover-only tooltip would hide the reason from keyboard and
 * screen-reader users.
 *
 * The live dot pulses through `opacity` only (`animate-pulse`), never a layout property.
 */

import { clsx } from 'clsx';
import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { isClosedEarly, type AnalysisStatusInfo } from '../model/analysisStatus';

/** Spelled out (not built from the value) so the i18n sync check sees every key. */
const CLOSED_REASON_KEY = {
  stalled: 'ANALYSIS_STATUS.CLOSED_REASON.STALLED',
  finalize_failed: 'ANALYSIS_STATUS.CLOSED_REASON.FINALIZE_FAILED',
} as const;

export interface AnalysisStatusBadgeProps {
  info: AnalysisStatusInfo | null | undefined;
  className?: string;
  'data-testid'?: string;
}

export function AnalysisStatusBadge({
  info,
  className,
  'data-testid': testId = 'analysis-status-badge',
}: AnalysisStatusBadgeProps) {
  const { t } = useI18n('entities');
  if (!info) return null;

  if (info.status === 'live') {
    return (
      <Badge
        variant="primary"
        data-testid={testId}
        data-analysis-status="live"
        className={clsx('shrink-0 gap-1', className)}
      >
        <span
          aria-hidden="true"
          className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-current"
        />
        {t('ANALYSIS_STATUS.LIVE')}
      </Badge>
    );
  }

  if (isClosedEarly(info)) {
    const reason = t(CLOSED_REASON_KEY[info.closedReason as keyof typeof CLOSED_REASON_KEY]);
    return (
      // Muted rather than a warning: the interview IS final, and what it holds is correct up
      // to its end; only its end came earlier than the hour's.
      <Badge
        variant="default"
        title={reason}
        data-testid={testId}
        data-analysis-status="final"
        data-closed-reason={info.closedReason ?? undefined}
        className={clsx('shrink-0', className)}
      >
        {t('ANALYSIS_STATUS.CLOSED_EARLY')}
        <span className="sr-only">. {reason}</span>
      </Badge>
    );
  }

  return (
    <Badge
      variant="default"
      data-testid={testId}
      data-analysis-status="final"
      className={clsx('shrink-0', className)}
    >
      {t('ANALYSIS_STATUS.FINAL')}
    </Badge>
  );
}
