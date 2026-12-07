import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { ViewBuilderRoute } from '@/features/entity-view-builder';

export const Route = createFileRoute('/_layout/settings/entity-views/$entityTypeId/edit')({
  component: EntityViewBuilderPage,
});

/**
 * The view builder, mounted inside the app shell.
 *
 * The gate (tenant feature flag AND authoring permission) lives in the feature component
 * rather than in `beforeLoad`: that is this repo's pattern — `metadata/entities.$entityId`
 * gates the same flag the same way — and it is the only one that can render the two
 * different refusals a disabled feature and a missing grant deserve.
 *
 * Wrapped in `QueryErrorResetBoundary` + `FeatureErrorBoundary`, as every other settings
 * route is. The renderer gives each canvas SECTION its own boundary, but a throw in the
 * inspector, the library, the bar or the store is outside all of those and would blank the
 * whole application.
 */
function EntityViewBuilderPage() {
  const { entityTypeId } = Route.useParams();
  const navigate = useNavigate();
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="EntityViewBuilder" onReset={reset}>
          <ViewBuilderRoute
            entityTypeId={entityTypeId}
            onExit={() => navigate({ to: '/settings' })}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
