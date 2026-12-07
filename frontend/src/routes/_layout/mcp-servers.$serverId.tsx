import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { McpServerDetailPage } from '@/features/agents/servers/McpServerDetailPage';
import { FeatureErrorBoundary } from '@/shared/components/errors';

// An MCP server's detail. The API decides who may read it.
export const Route = createFileRoute('/_layout/mcp-servers/$serverId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { serverId } = Route.useParams();
  return (
    <RequirePermission action="read" subject="Agent">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="McpServerDetail" onReset={reset}>
            <McpServerDetailPage serverId={serverId} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
