import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { IdentityReviewScreen } from '@/features/review/components/identity-screen/IdentityReviewScreen';

export interface IdentityReviewSearch {
  /** The question to open on: its review id. */
  item?: string;
}

// The identity review screen. Gated on Review:read by the parent `/_layout/review` route.
export const Route = createFileRoute('/_layout/review/identity')({
  validateSearch: (search: Record<string, unknown>): IdentityReviewSearch => ({
    item: typeof search.item === 'string' && search.item ? search.item : undefined,
  }),
  component: RouteComponent,
});

function RouteComponent() {
  const { item } = Route.useSearch();
  const navigate = useNavigate();
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="IdentityReview" onReset={reset}>
          <IdentityReviewScreen
            itemId={item}
            // `replace`: moving between questions is not a page the Back button returns to.
            onItemChange={(reviewId) =>
              void navigate({
                to: '/review/identity',
                search: reviewId ? { item: reviewId } : {},
                replace: true,
              })
            }
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
