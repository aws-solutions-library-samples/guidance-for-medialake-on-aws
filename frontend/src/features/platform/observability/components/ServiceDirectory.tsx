/**
 * ServiceDirectory — a grid of every domain with its live band, linking to that
 * domain's service dashboard.
 *
 * The entry point the platform overview was missing: it had one "Observability" tile
 * for the whole timeline, and no way to go straight to the one service an operator
 * already suspects. This turns the per-subject health the summary endpoint already
 * returns into a navigable directory — band dot, issue count and pending-failure
 * count per card — so the collapsed view answers "which services need attention"
 * before anything is clicked.
 *
 * Sorted worst-first (error, then degraded, then unknown, then healthy) so the cards
 * that matter lead, with the domain name breaking ties for a stable order. It reuses
 * {@link useCurrentHealth}, which the timeline page already loads, so on the
 * observability surface this is free.
 */

import { useMemo } from 'react';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';
import { Spinner } from '@/shared/components/ui/primitives';
import { resolveBand, type HealthBand } from '@/shared/types/health';
import { useCurrentHealth } from '../api';
import type { HealthSubjectSummary, ObservabilitySpan } from '../types';
import type { SpanSearch } from '../utils/span';
import { PLATFORM_ROW_ID } from '../types';
import { domainLabel } from '../utils/labels';
import { BandBadge } from './BandBadge';

export interface ServiceDirectoryProps {
  window: ObservabilitySpan;
  /** Search params carried to a service page, so a zoomed range follows the click. */
  linkSearch?: SpanSearch;
}

/** Worst-first triage order; the platform rollup row is excluded from the grid. */
const BAND_RANK: Record<HealthBand, number> = {
  error: 0,
  degraded: 1,
  unknown: 2,
  healthy: 3,
};

export function ServiceDirectory({ window, linkSearch }: ServiceDirectoryProps) {
  const { t } = useI18n('settings');
  const { data, isLoading, isError } = useCurrentHealth(window);

  const subjects = useMemo(() => {
    const rows = (data?.subjects ?? []).filter((subject) => subject.id !== PLATFORM_ROW_ID);
    return [...rows].sort((a, b) => {
      const rank = BAND_RANK[resolveBand(a.band)] - BAND_RANK[resolveBand(b.band)];
      return rank !== 0 ? rank : a.id.localeCompare(b.id);
    });
  }, [data]);

  if (isLoading) {
    return (
      <div className="flex justify-center py-8">
        <Spinner size="sm" />
      </div>
    );
  }

  if (isError) {
    return (
      <p className="py-6 text-center text-sm text-danger">
        {t('PLATFORM_OBSERVABILITY.SERVICE.DIRECTORY_FAILED')}
      </p>
    );
  }

  if (subjects.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-text-secondary">
        {t('PLATFORM_OBSERVABILITY.SERVICE.DIRECTORY_EMPTY')}
      </p>
    );
  }

  return (
    <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {subjects.map((subject) => (
        <li key={subject.id}>
          <ServiceCard subject={subject} linkSearch={linkSearch} />
        </li>
      ))}
    </ul>
  );
}

function ServiceCard({
  subject,
  linkSearch,
}: {
  subject: HealthSubjectSummary;
  linkSearch?: SpanSearch;
}) {
  const { t } = useI18n('settings');
  const issueCount = subject.issues.length;

  return (
    <Link
      to="/platform/observability/$domain"
      params={{ domain: subject.id }}
      search={linkSearch ?? {}}
      className={`${surfaceClasses('card', { hover: true })} block p-4`}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="min-w-0 truncate text-sm font-medium text-text" title={subject.id}>
          {domainLabel(t, subject.id)}
        </span>
        <BandBadge band={subject.band} showDot />
      </div>
      <div className="mt-2 flex flex-wrap gap-3 text-xs text-text-secondary">
        <span>
          {issueCount > 0
            ? t('PLATFORM_OBSERVABILITY.SERVICE.CARD_ISSUES', { count: issueCount })
            : t('PLATFORM_OBSERVABILITY.SERVICE.CARD_NO_ISSUES')}
        </span>
        {subject.pendingFailures > 0 && (
          <span className="text-status-warning-text">
            {t('PLATFORM_OBSERVABILITY.SERVICE.CARD_PENDING', {
              count: subject.pendingFailures,
            })}
          </span>
        )}
      </div>
    </Link>
  );
}
