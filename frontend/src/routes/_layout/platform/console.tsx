/**
 * `/platform/console` — the platform service console.
 *
 * Replaces the two routes that both rendered `ServiceHealthPage`:
 * `/platform/health` and `/settings/service-health`. Two URLs for one component is a
 * maintenance trap on its own, but the specific problem was that they were gated
 * differently — `/platform/health` carried no `RequirePermission` of its own and
 * relied entirely on the parent layout, while `/settings/service-health` gated
 * explicitly. Two gates for one screen is one gate too many to keep in step.
 *
 * Gated on `manage` / `Platform`, which is the subject `platform.console` maps to.
 * That is a genuinely larger grant than reading health — this page runs arbitrary
 * OpenSearch and Neptune queries — and separating it from
 * `read` / `PlatformObservability` is the whole point of the split.
 */

import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { ConsolePage } from '@/features/platform/console';
import { FeatureErrorBoundary } from '@/shared/components/errors';

export const Route = createFileRoute('/_layout/platform/console')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="manage" subject="Platform">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="PlatformConsole" onReset={reset}>
            <ConsolePage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
