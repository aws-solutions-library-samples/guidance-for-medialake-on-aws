/**
 * Import job detail — `/workflows/templates/imports/$jobId`.
 *
 * A job has its **own address**, independent of the entry it came from: the entry may
 * later be deprecated, retargeted or hidden, and the record of what a tenant did must
 * outlive all three. That is also why the id is the only thing in the path — no plane,
 * no entry id, nothing that could go stale.
 *
 * The `imports` segment sits where a `$entryId` would. TanStack Router auto-sorts
 * index → static → dynamic regardless of definition order, so no special handling is
 * needed and this file does not fight the sibling dynamic route.
 */
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { JobDetailPage } from '@/features/templates/JobDetailPage';
import { FeatureErrorBoundary } from '@/shared/components/errors';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- route tree regeneration resolves this type
export const Route = createFileRoute('/_layout/workflows/templates/imports/$jobId' as any)({
  component: ImportJobRoute,
});

function ImportJobRoute() {
  const { jobId } = Route.useParams() as { jobId: string };

  return (
    // The existing Workflow subject, as everywhere else in this feature — no new CASL
    // subject in V1.
    <RequirePermission action="read" subject="Workflow">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="TemplateImportJob" onReset={reset}>
            <JobDetailPage jobId={jobId} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
