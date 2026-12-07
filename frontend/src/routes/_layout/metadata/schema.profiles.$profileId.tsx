import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { ProfileDetailPage } from '@/features/schema';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type on next dev run.
export const Route = createFileRoute('/_layout/metadata/schema/profiles/$profileId' as any)({
  component: SchemaProfileDetailRoute,
});

function SchemaProfileDetailRoute() {
  const { profileId } = Route.useParams();
  // `update`, for the same reason as the block detail: this page exists to add and remove
  // mounts, so a read-only visitor would find every affordance refused.
  return (
    <RequirePermission action="update" subject="Schema">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="SchemaProfileDetail" onReset={reset}>
            <ProfileDetailPage profileId={profileId as string} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
