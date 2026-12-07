import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { NodeCatalogPage } from '@/features/settings/nodes';

// The node catalog is workflow tooling, not a tenant setting — it belongs
// alongside the rest of the Workflows library. Gated on `update Node`, mirroring
// the backend's `nodes:update` at the edge (the catalog writes are additionally
// admin-governed in-handler). Previously `update Workflow`, which named a
// different capability family than the routes the page actually calls.
export const Route = createFileRoute('/_layout/workflows/nodes')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="update" subject="Node">
      <NodeCatalogPage />
    </RequirePermission>
  );
}
