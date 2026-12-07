import { createFileRoute, Outlet } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';

export const Route = createFileRoute('/_layout/assets')({
  component: AssetsLayout,
});

function AssetsLayout() {
  return (
    <RequirePermission action="read" subject="Asset">
      <Outlet />
    </RequirePermission>
  );
}
