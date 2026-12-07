import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { FieldsPage } from '@/features/schema';

// Index route for `/metadata/schema` — the landing page for schema authoring.
//
// It renders FIELDS rather than a registry list, and that follows from the model: the V2
// authoring order is Field → Block → major → Profile → Mount, so the first thing an author
// needs is the field catalog. There is nothing above it to list — a "registry" of everything
// would be three different resource kinds in one table.
//
// This replaced the V1 typed-schema registry (`features/schema-builder`), which was deleted
// with the rest of the V1 surface. Kept as an `index` route rather than collapsed into
// `schema.fields` so that `/metadata/schema` — the path the Schema rail icon and every
// existing bookmark point at — still resolves rather than 404ing.
export const Route = createFileRoute('/_layout/metadata/schema/')({
  component: SchemaLandingRoute,
});

function SchemaLandingRoute() {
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
