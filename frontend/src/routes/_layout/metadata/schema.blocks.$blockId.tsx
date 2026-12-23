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
  // `read`: a viewer reads a block's fields, versions, settings and index state. The page
  // hides or disables each action the caller's grants do not cover (`useSchemaPermissions`),
  // and the server refuses it regardless.
  return (
    <RequirePermission action="read" subject="Schema">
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
