import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { IdentityQueuePage } from '@/features/review/pages/IdentityQueuePage';

// The person identity queue. Gated on Review:read by the parent
// `/_layout/review` route.
export const Route = createFileRoute('/_layout/review/identity')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="IdentityQueue" onReset={reset}>
          <IdentityQueuePage />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
