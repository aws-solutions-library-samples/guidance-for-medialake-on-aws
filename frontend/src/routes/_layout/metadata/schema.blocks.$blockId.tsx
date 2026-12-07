import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { BlockDetailPage } from '@/features/schema';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type on next dev run.
export const Route = createFileRoute('/_layout/metadata/schema/blocks/$blockId' as any)({
  component: SchemaBlockDetailRoute,
});

function SchemaBlockDetailRoute() {
  const { blockId } = Route.useParams();
  // `update` rather than `read`: this page's reason to exist is the major lifecycle —
  // drafting, publishing, deprecating, archiving. A read-only visitor would see every
  // action refused, so the gate matches what the page is for.
  return (
    <RequirePermission action="update" subject="Schema">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="SchemaBlockDetail" onReset={reset}>
            <BlockDetailPage blockId={blockId as string} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
