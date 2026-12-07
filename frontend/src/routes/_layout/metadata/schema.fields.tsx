import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { FieldsPage } from '@/features/schema';

// Dot-flattened sibling of `schema.index`, matching the convention its comment describes:
// the index route serves `/metadata/schema` so these siblings render in their own right
// rather than being shadowed by the list.
export const Route = createFileRoute('/_layout/metadata/schema/fields')({
  component: SchemaFieldsRoute,
});

function SchemaFieldsRoute() {
  return (
    <RequirePermission action="read" subject="Schema">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="SchemaFields" onReset={reset}>
            <FieldsPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
