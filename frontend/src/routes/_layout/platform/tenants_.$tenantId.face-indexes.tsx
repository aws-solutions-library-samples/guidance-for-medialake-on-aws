/**
 * `/platform/tenants/$tenantId/face-indexes` — one tenant's face indexes, managed by a
 * platform administrator (tenant-face-indexes Req 7).
 *
 * The `tenants_` segment keeps this OUT of the `/platform/tenants` route's tree: the
 * tenants console is a leaf page with no outlet, so a nested child would never render.
 *
 * Gated on `read PlatformFaceIndex` — the platform capability `platform.faces:read`,
 * which a tenant `*:*` does not imply. Write affordances are gated again inside the page.
 */

import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute, useParams } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { FaceIndexesPage } from '@/features/platform/face-indexes';

export const Route = createFileRoute('/_layout/platform/tenants_/$tenantId/face-indexes')({
  component: RouteComponent,
});

function RouteComponent() {
  const { tenantId } = useParams({ from: '/_layout/platform/tenants_/$tenantId/face-indexes' });
  return (
    <RequirePermission action="read" subject="PlatformFaceIndex">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="PlatformFaceIndexes" onReset={reset}>
            <FaceIndexesPage tenantId={tenantId} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
