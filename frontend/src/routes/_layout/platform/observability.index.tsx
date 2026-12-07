/**
 * `/platform/observability` — the band timeline, the primary observability view.
 *
 * Gated on `read` / `PlatformObservability` rather than inheriting the parent
 * layout's `manage` / `Platform` gate alone. The two are different privileges: a
 * platform admin can hold the console scope without the observability one, and the
 * whole reason `platform.observability` exists as its own resource is so an operator
 * can be given the failed-message inbox without a query shell for OpenSearch and
 * Neptune. Gating on the parent's subject would erase that distinction in the UI
 * even though the API enforces it.
 *
 * The span is URL state (`?window=`, or `?from=&to=` epoch seconds while zoomed),
 * so a zoom survives a refresh, can be pasted into an incident channel, and is
 * carried to a service page when the operator drills in.
 */

import { useCallback, useMemo } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import {
  DEFAULT_OBSERVABILITY_WINDOW,
  DlqInbox,
  MetricPanel,
  PlatformTimeline,
  QueueTable,
  ServiceDirectory,
  useCurrentHealth,
  useManagedQueues,
  useObservabilityMetrics,
  type ObservabilitySpan,
  type ObservabilityWindow,
} from '@/features/platform/observability';
import {
  searchForSpan,
  spanFromSearch,
  validateSpanSearch,
} from '@/features/platform/observability/utils/span';
import { TimeBrushContext } from '@/features/platform/observability/components/timeBrushContext';
import { makeRange } from '@/features/platform/observability/utils/span';

export const Route = createFileRoute('/_layout/platform/observability/')({
  validateSearch: validateSpanSearch,
  component: RouteComponent,
});

function ObservabilityOverview() {
  const { t } = useI18n('settings');
  const navigate = useNavigate();
  const search = Route.useSearch();
  const window = useMemo(() => spanFromSearch(search), [search]);
  const baseWindow: ObservabilityWindow = search.window ?? DEFAULT_OBSERVABILITY_WINDOW;
  const linkSearch = searchForSpan(window, baseWindow);

  const setWindow = useCallback(
    (label: ObservabilityWindow) =>
      navigate({ to: '.', search: searchForSpan(label, label), replace: true }),
    [navigate]
  );
  // A zoom is a navigation entry, so Back steps out of it.
  const setSpan = useCallback(
    (span: ObservabilitySpan) => navigate({ to: '.', search: searchForSpan(span, baseWindow) }),
    [navigate, baseWindow]
  );
  const brush = useCallback(
    (start: Date, end: Date) => setSpan(makeRange(start.getTime(), end.getTime())),
    [setSpan]
  );

  const queues = useManagedQueues();
  const health = useCurrentHealth(window);
  // Empty domain selects the edge-level REST API series.
  const metrics = useObservabilityMetrics('', window);

  return (
    <TimeBrushContext.Provider value={brush}>
      <div className="space-y-4 p-4">
        <PlatformTimeline
          window={window}
          baseWindow={baseWindow}
          onWindowChange={setWindow}
          onSpanChange={setSpan}
          onSelectDomain={(domain) =>
            navigate({
              to: '/platform/observability/$domain',
              params: { domain },
              search: linkSearch,
            })
          }
        />

        {/* The service directory: every domain as a navigable card with its live band,
          so an operator can jump straight to the one service they suspect instead of
          reading the timeline for it. Reuses the same current-health read the
          timeline summary already loads. */}
        <section className="space-y-2" data-onboarding="platform-observability-services">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-text-secondary">
            {t('PLATFORM_OBSERVABILITY.SERVICE.DIRECTORY_TITLE')}
          </h2>
          <ServiceDirectory window={window} linkSearch={linkSearch} />
        </section>

        {/* The cap is surfaced rather than swallowed: a truncated count is a different
          statement from an exact one, and an operator sizing an incident needs to
          know which they are looking at. A failed summary read is surfaced too — it
          previously rendered nothing, making "the pending counts are broken" look
          identical to "there is nothing pending". */}
        {health.isError && (
          <p className="rounded-md bg-status-error-bg px-3 py-2 text-sm text-status-error-text">
            {t('PLATFORM_OBSERVABILITY.LOAD_FAILED')}
          </p>
        )}
        {health.data?.pendingCapped && (
          <p className="rounded-md bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text">
            {t('PLATFORM_OBSERVABILITY.PENDING_CAPPED')}
          </p>
        )}

        {/* Edge-level REST API series — "is the platform serving requests" is the
          platform-scoped counterpart of a domain's invocation count. Loading and
          failure render as themselves: `{metrics.data && ...}` was the previous
          shape, under which a failed metrics read and metrics still loading were
          both an unexplained blank where two panels should be. */}
        {metrics.isLoading ? (
          <div className="flex items-center justify-center gap-2 py-8 text-sm text-text-secondary">
            <Spinner size="sm" />
            {t('PLATFORM_OBSERVABILITY.METRICS.LOADING')}
          </div>
        ) : metrics.isError ? (
          <div className="rounded-md bg-status-error-bg px-3 py-2 text-sm text-status-error-text">
            {t('PLATFORM_OBSERVABILITY.METRICS.LOAD_FAILED')}{' '}
            <Button size="sm" variant="ghost" onPress={() => metrics.refetch()}>
              {t('PLATFORM_OBSERVABILITY.RETRY')}
            </Button>
          </div>
        ) : metrics.data ? (
          <div className="grid gap-4 lg:grid-cols-2">
            <MetricPanel
              title={t('PLATFORM_OBSERVABILITY.METRICS.API_TRAFFIC')}
              series={metrics.data.series}
              metrics={['apiCount', 'api4xx', 'api5xx']}
            />
            <MetricPanel
              title={t('PLATFORM_OBSERVABILITY.METRICS.API_LATENCY')}
              series={metrics.data.series}
              metrics={['apiLatencyP95']}
              unit="milliseconds"
            />
          </div>
        ) : null}

        <DlqInbox />

        {/* Loading and failure render as themselves. `{queues.data && ...}` was the
          previous shape, under which both states rendered nothing at all — a silent
          absence a reader cannot distinguish from the table having no rows. */}
        {queues.isLoading ? (
          <div className="flex items-center justify-center gap-2 py-8 text-sm text-text-secondary">
            <Spinner size="sm" />
            {t('PLATFORM_OBSERVABILITY.QUEUES.LOADING')}
          </div>
        ) : queues.isError ? (
          <div className="rounded-md bg-status-error-bg px-3 py-2 text-sm text-status-error-text">
            {t('PLATFORM_OBSERVABILITY.QUEUES.LOAD_FAILED')}{' '}
            <Button size="sm" variant="ghost" onPress={() => queues.refetch()}>
              {t('PLATFORM_OBSERVABILITY.RETRY')}
            </Button>
          </div>
        ) : queues.data ? (
          <QueueTable queues={queues.data.queues} />
        ) : null}
      </div>
    </TimeBrushContext.Provider>
  );
}

function RouteComponent() {
  return (
    <RequirePermission action="read" subject="PlatformObservability">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="PlatformObservability" onReset={reset}>
            <ObservabilityOverview />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
