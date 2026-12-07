/**
 * Import route page — `/workflows/templates/$entryId/import?plane=&version=&job=`.
 *
 * One of the four template addresses. The trailing underscore in the filename
 * un-nests this route from `templates.$entryId` (which renders the entry detail
 * page and has no Outlet); the URL keeps the plain `/$entryId/import` shape.
 *
 * `?job=` appears after submission: this address then shows the job itself, so
 * it and `/workflows/templates/imports/{jobId}` deliberately show the same job.
 */
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import type { EntryPlane } from '@/features/templates/api';
import { ImportRoutePage } from '@/features/templates/ImportRoutePage';
import { FeatureErrorBoundary } from '@/shared/components/errors';

interface ImportSearch {
  plane: EntryPlane;
  version: string;
  job?: string;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- route tree regeneration resolves this type
export const Route = createFileRoute('/_layout/workflows/templates/$entryId_/import' as any)({
  component: ImportRoute,
  validateSearch: (search: Record<string, unknown>): ImportSearch => ({
    plane: search.plane === 'resource' ? 'resource' : 'package',
    version: typeof search.version === 'string' ? search.version : '',
    job: typeof search.job === 'string' && search.job ? search.job : undefined,
  }),
});

function ImportRoute() {
  const { entryId } = Route.useParams() as { entryId: string };
  const { plane, version, job } = Route.useSearch() as ImportSearch;

  return (
    // Same gate as the catalog (no new CASL subject in V1). The import
    // permission itself is enforced server-side; the preview's eligibility block
    // and error surface carry the refusal.
    <RequirePermission action="read" subject="Workflow">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="TemplateImport" onReset={reset}>
            <ImportRoutePage plane={plane} entryId={entryId} version={version} jobId={job} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
