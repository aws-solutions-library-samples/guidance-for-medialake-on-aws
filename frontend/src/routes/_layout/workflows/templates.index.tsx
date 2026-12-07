import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { TemplatesCatalogPage } from '@/features/templates/TemplatesCatalogPage';

export const Route = createFileRoute('/_layout/workflows/templates/')({
  component: TemplatesRoute,
  // `?view=imports` is one of the four template addresses: the imports view lives
  // on the Templates page, and the address survives a share/reload. The catalog
  // is the bare address — `view` is only present when it says something.
  validateSearch: (search: Record<string, unknown>): { view?: 'imports' | 'installed' } =>
    search.view === 'imports' || search.view === 'installed' ? { view: search.view } : {},
});

function TemplatesRoute() {
  const { view } = Route.useSearch();
  const navigate = Route.useNavigate();

  return (
    // Gates on the existing Workflow subject — no new CASL subject in V1.
    <RequirePermission action="read" subject="Workflow">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="Templates" onReset={reset}>
            <TemplatesCatalogPage
              view={view ?? 'catalog'}
              onViewChange={(next) =>
                void navigate({ search: next === 'catalog' ? {} : { view: next } })
              }
            />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
