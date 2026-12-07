import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { ReviewDetailRoute } from '@/features/review/ReviewDetailRoute';

export const Route = createFileRoute('/_layout/review/$reviewId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { reviewId } = Route.useParams();
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="ReviewDetail" onReset={reset}>
          <ReviewDetailRoute reviewId={reviewId} />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
