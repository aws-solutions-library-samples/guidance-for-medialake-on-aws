/**
 * Catalog entry detail — `/workflows/templates/$entryId?plane=package|resource`.
 *
 * The plane rides in the URL rather than being guessed. Packages and standalone
 * resources are read from different endpoints, so without it the page would have
 * to probe one and fall back to the other — two requests and a 404 in the log for
 * every resource anyone opens. Keeping it in the search string also keeps the URL
 * self-describing, so a shared link resolves without a second lookup.
 */
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { EntryDetailPage } from '@/features/templates/EntryDetailPage';
import type { EntryPlane } from '@/features/templates/api';
import { FeatureErrorBoundary } from '@/shared/components/errors';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- route tree regeneration resolves this type
export const Route = createFileRoute('/_layout/workflows/templates/$entryId' as any)({
  component: TemplateEntryRoute,
  validateSearch: (search: Record<string, unknown>): { plane: EntryPlane } => ({
    plane: search.plane === 'resource' ? 'resource' : 'package',
  }),
});

function TemplateEntryRoute() {
  const { entryId } = Route.useParams() as { entryId: string };
  const { plane } = Route.useSearch() as { plane: EntryPlane };

  return (
    // Same gate as the catalog: the existing Workflow subject, no new CASL
    // subject in V1.
    <RequirePermission action="read" subject="Workflow">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="TemplateEntryDetail" onReset={reset}>
            <EntryDetailPage plane={plane} entryId={entryId} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
