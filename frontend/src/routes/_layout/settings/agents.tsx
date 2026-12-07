import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { AgentsAndToolsPage } from '@/features/agents/management/ManagementPages';
import { FeatureErrorBoundary } from '@/shared/components/errors';

export const Route = createFileRoute('/_layout/settings/agents')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="manage" subject="Agent">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="AgentsAndTools" onReset={reset}>
            <AgentsAndToolsPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
