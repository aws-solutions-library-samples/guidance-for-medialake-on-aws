import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { DuplicateReviewPage } from '@/features/duplicate-review';

export const Route = createFileRoute('/_layout/assets/duplicate-review')({
  component: DuplicateReviewRoute,
});

function DuplicateReviewRoute() {
  return (
    <RequirePermission action="update" subject="Asset">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="duplicate-review" onReset={reset}>
            <DuplicateReviewPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
