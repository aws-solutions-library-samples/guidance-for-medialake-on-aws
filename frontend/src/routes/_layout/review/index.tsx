import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { ReviewPage } from '@/features/review';

export const Route = createFileRoute('/_layout/review/')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="Review" onReset={reset}>
          <ReviewPage />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
