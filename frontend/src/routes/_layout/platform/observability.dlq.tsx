/**
 * `/platform/observability/dlq` — the failed-message inbox on its own route.
 *
 * The inbox also appears on the overview, but it gets a dedicated URL because it is
 * the thing an alarm notification should be able to link straight to. An alarm that
 * fires at 03:00 and points at a page where the operator then has to scroll to find
 * the failures is worse than one that lands on them.
 *
 * `?search=` pre-fills the inbox search, so a queue table's dead-letter count can
 * link straight to that queue's failures.
 */

import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute, Link } from '@tanstack/react-router';
import { ArrowLeft } from 'lucide-react';
import { RequirePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { DlqInbox } from '@/features/platform/observability';

export const Route = createFileRoute('/_layout/platform/observability/dlq')({
  validateSearch: (search: Record<string, unknown>): { search?: string } => ({
    search: typeof search.search === 'string' && search.search.trim() ? search.search : undefined,
  }),
  component: RouteComponent,
});

function InboxPage() {
  const { t } = useI18n('settings');
  const { search } = Route.useSearch();

  return (
    <div className="space-y-4 p-4">
      <Link
        to="/platform/observability"
        className="inline-flex items-center gap-1.5 text-sm text-text-secondary hover:text-text"
      >
        <ArrowLeft aria-hidden="true" className="h-4 w-4" />
        {t('PLATFORM_OBSERVABILITY.DOMAIN.BACK')}
      </Link>
      {/* Keyed so following a second link to this page re-seeds the search. */}
      <DlqInbox key={search ?? ''} initialSearch={search} />
    </div>
  );
}

function RouteComponent() {
  return (
    <RequirePermission action="read" subject="PlatformObservability">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="PlatformObservabilityInbox" onReset={reset}>
            <InboxPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
