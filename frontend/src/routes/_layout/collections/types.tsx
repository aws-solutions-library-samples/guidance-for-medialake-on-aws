import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { TypesAdminPage } from '@/features/collections/admin/types';

export const Route = createFileRoute('/_layout/collections/types')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="list" subject="CollectionType">
      <TypesAdminPage />
    </RequirePermission>
  );
}
