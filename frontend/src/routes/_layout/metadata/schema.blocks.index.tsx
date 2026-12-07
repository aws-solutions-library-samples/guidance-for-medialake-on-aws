import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { BlocksPage } from '@/features/schema';

// An `index` route rather than `schema.blocks.tsx`, so the sibling
// `schema.blocks.$blockId` detail route renders in its own right instead of being shadowed
// by the list — the same reason `schema.index` exists rather than `schema.tsx`.
export const Route = createFileRoute('/_layout/metadata/schema/blocks/')({
  component: SchemaBlocksRoute,
});

function SchemaBlocksRoute() {
  return (
    <RequirePermission action="read" subject="Schema">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="SchemaBlocks" onReset={reset}>
            <BlocksPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
