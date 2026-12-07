/**
 * `/platform/observability/$domain` — one domain's service dashboard, the
 * drill-down from a timeline segment or a domain name.
 *
 * Renders {@link ServiceDetailPage}: an Overview tab (band, issues, aggregate
 * charts, queue table, self-test, external links), a Functions tab (per-Lambda
 * charts) and a Queues tab (depth/age over time). The tabbed page owns its own
 * window selector and back link.
 */

import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useCallback, useMemo } from 'react';
import { createFileRoute, useNavigate, useParams } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import {
  DEFAULT_OBSERVABILITY_WINDOW,
  ServiceDetailPage,
  type ObservabilitySpan,
  type ObservabilityWindow,
} from '@/features/platform/observability';
import {
  searchForSpan,
  spanFromSearch,
  validateSpanSearch,
} from '@/features/platform/observability/utils/span';

export const Route = createFileRoute('/_layout/platform/observability/$domain')({
  // Same span params as the overview, so a zoom carries across the drill-down.
  validateSearch: validateSpanSearch,
  component: RouteComponent,
});

/**
 * AWS context for the external-diagnostics links, from build-time env.
 *
 * Read here rather than inside the component so a missing value is visibly absent
 * (the section renders no links) instead of producing a console URL that points at
 * the wrong account.
 */
const AWS_REGION = import.meta.env.VITE_AWS_REGION as string | undefined;
const AWS_ACCOUNT_ID = import.meta.env.VITE_AWS_ACCOUNT_ID as string | undefined;
const RESOURCE_NAME_PREFIX = import.meta.env.VITE_RESOURCE_NAME_PREFIX as string | undefined;

function DomainDetail() {
  const { domain } = useParams({ from: '/_layout/platform/observability/$domain' });
  const navigate = useNavigate();
  const search = Route.useSearch();
  const span = useMemo(() => spanFromSearch(search), [search]);
  const baseWindow: ObservabilityWindow = search.window ?? DEFAULT_OBSERVABILITY_WINDOW;
  const onSpanChange = useCallback(
    (next: ObservabilitySpan, base: ObservabilityWindow) =>
      navigate({ to: '.', search: searchForSpan(next, base), replace: next === base }),
    [navigate]
  );

  return (
    <ServiceDetailPage
      domain={domain}
      accountId={AWS_ACCOUNT_ID}
      region={AWS_REGION}
      namePrefix={RESOURCE_NAME_PREFIX}
      span={span}
      baseWindow={baseWindow}
      onSpanChange={onSpanChange}
    />
  );
}

function RouteComponent() {
  return (
    <RequirePermission action="read" subject="PlatformObservability">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="PlatformObservabilityDomain" onReset={reset}>
            <DomainDetail />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
