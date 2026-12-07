import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { ProfilesPage } from '@/features/schema';

export const Route = createFileRoute('/_layout/metadata/schema/profiles/')({
  component: SchemaProfilesRoute,
});

function SchemaProfilesRoute() {
  return (
    <RequirePermission action="read" subject="Schema">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="SchemaProfiles" onReset={reset}>
            <ProfilesPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
