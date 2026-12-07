import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { CollectionDetailRoute } from '@/features/collections/CollectionDetailRoute';

export const Route = createFileRoute('/_layout/collections/$collectionId')({
  component: RouteComponent,
});

function RouteComponent() {
  const { collectionId } = Route.useParams();
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="CollectionDetail" onReset={reset}>
          <CollectionDetailRoute collectionId={collectionId} />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
