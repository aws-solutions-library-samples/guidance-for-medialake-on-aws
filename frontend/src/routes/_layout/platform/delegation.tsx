import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { DelegationConsole } from '@/features/settings/delegation/components/DelegationConsole';
import { useTenantContext } from '@/features/tenants/hooks/useTenantContext';

export const Route = createFileRoute('/_layout/platform/delegation')({
  component: RouteComponent,
});

function RouteComponent() {
  // The platform admin manages delegation for the tenant in context; falls back
  // to 'default' when no tenant is active (platform admins always have one).
  const { currentTenantId } = useTenantContext();
  const tenantId = currentTenantId ?? 'default';
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="DelegationConsole" onReset={reset}>
          <DelegationConsole tenantId={tenantId} />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
