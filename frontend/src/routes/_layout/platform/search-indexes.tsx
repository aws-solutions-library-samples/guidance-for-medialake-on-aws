import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { SearchIndexesPage } from '@/features/settings/search-indexes/components/SearchIndexesPage';

// Platform plane: OpenSearch index management is platform infrastructure, not a
// per-tenant setting. Adds the affordance gate the settings route lacked (it
// previously relied solely on the backend); mirrors the config `Setting` grant.
export const Route = createFileRoute('/_layout/platform/search-indexes')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="manage" subject="Setting">
      <SearchIndexesPage />
    </RequirePermission>
  );
}
