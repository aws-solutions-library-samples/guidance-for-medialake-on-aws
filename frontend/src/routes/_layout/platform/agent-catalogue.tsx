import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { AgentCataloguePage } from '@/features/agents/management/ManagementPages';
import { FeatureErrorBoundary } from '@/shared/components/errors';

export const Route = createFileRoute('/_layout/platform/agent-catalogue')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="manage" subject="PlatformAgent">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="AgentCatalogue" onReset={reset}>
            <AgentCataloguePage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
