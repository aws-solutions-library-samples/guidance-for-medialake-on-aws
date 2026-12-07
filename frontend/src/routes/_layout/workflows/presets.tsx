import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PresetManagementPage } from '@/features/presets';

interface PresetsSearch {
  nodeId?: string;
  presetId?: string;
  /**
   * Grid sort, in the shared `?sort=field` / `?sort=-field` form
   * (`serializeSorting`). Declared here because `validateSearch` STRIPS anything it
   * does not return — without this the page's sort would be written to the URL and
   * dropped on the same navigation, so a shared or reloaded link silently reverted
   * to the default order.
   */
  sort?: string;
}

export const Route = createFileRoute('/_layout/workflows/presets')({
  validateSearch: (search: Record<string, unknown>): PresetsSearch => ({
    nodeId: typeof search.nodeId === 'string' ? search.nodeId : undefined,
    presetId: typeof search.presetId === 'string' ? search.presetId : undefined,
    sort: typeof search.sort === 'string' ? search.sort : undefined,
  }),
  component: PresetsRoute,
});

function PresetsRoute() {
  return (
    <RequirePermission action="read" subject="Node">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="Presets" onReset={reset}>
            <PresetManagementPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
