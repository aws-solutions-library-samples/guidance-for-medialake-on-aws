/**
 * `/platform/cost` — cross-domain cost, and whether it reconciles.
 *
 * Gated on `manage` / `Platform` like its siblings. This is deliberately a platform
 * surface rather than a tenant-facing one: it aggregates across every domain, and
 * the reconciliation verdict it shows is operational information about whether the
 * platform's own pricing agrees with the AWS bill. If tenant-facing chargeback
 * lands, it belongs in its own analytics area with its own permissions model, not
 * here.
 */

import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { CostPage } from '@/features/platform/cost';
import { FeatureErrorBoundary } from '@/shared/components/errors';

export const Route = createFileRoute('/_layout/platform/cost')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="manage" subject="Platform">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="PlatformCost" onReset={reset}>
            <CostPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
