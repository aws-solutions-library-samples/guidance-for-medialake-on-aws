import { createFileRoute } from '@tanstack/react-router';
import { lazy, Suspense } from 'react';

const AgentDetailPage = lazy(() =>
  import('@/features/agents/components/AgentDetailPage').then((m) => ({
    default: m.AgentDetailPage,
  }))
);

export const Route = createFileRoute('/_layout/workflows/agents/$agentId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { agentId } = Route.useParams();

  return (
    <Suspense
      fallback={
        <div className="flex items-center justify-center h-full">
          <div className="animate-spin h-6 w-6 border-2 border-primary border-t-transparent rounded-full" />
        </div>
      }
    >
      <AgentDetailPage agentId={agentId} />
    </Suspense>
  );
}
