import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { RegionsListPage } from '@/features/settings/regions';

// Platform plane: multi-region satellite topology is platform-wide
// infrastructure, not a per-tenant setting. Gate unchanged (config `Setting`).
export const Route = createFileRoute('/_layout/platform/regions')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="manage" subject="Setting">
      <RegionsListPage />
    </RequirePermission>
  );
}
