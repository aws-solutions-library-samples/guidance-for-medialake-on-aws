import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PlatformOverview } from '@/features/platform/overview';

export const Route = createFileRoute('/_layout/platform/')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="PlatformOverview" onReset={reset}>
          <PlatformOverview />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
