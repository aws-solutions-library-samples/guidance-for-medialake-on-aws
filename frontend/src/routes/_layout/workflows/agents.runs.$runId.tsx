import { createFileRoute } from '@tanstack/react-router';
import { lazy, Suspense } from 'react';

const RunDetailPage = lazy(() =>
  import('@/features/agents/components/RunDetailPage').then((m) => ({
    default: m.RunDetailPage,
  }))
);

// Run detail. `?step=<toolCallId>` opens that step's inspector.
export const Route = createFileRoute('/_layout/workflows/agents/runs/$runId')({
  validateSearch: (search: Record<string, unknown>): { step?: string } =>
    typeof search.step === 'string' && search.step ? { step: search.step } : {},
  component: RouteComponent,
});

function RouteComponent() {
  const { runId } = Route.useParams();
  const { step } = Route.useSearch();
  return (
    <Suspense
      fallback={
        <div className="flex items-center justify-center h-full">
          <div className="animate-spin h-6 w-6 border-2 border-primary border-t-transparent rounded-full" />
        </div>
      }
    >
      <RunDetailPage runId={runId} initialStepId={step} />
    </Suspense>
  );
}
