import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { RequirePermission } from '@/authorization';
import { ApiKeysPanel } from '@/features/settings/api-keys/components/ApiKeysPanel';

export const Route = createFileRoute('/_layout/settings/api')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="read" subject="ApiKey">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="ApiKeysPanel" onReset={reset}>
            <ApiKeysPanel />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
