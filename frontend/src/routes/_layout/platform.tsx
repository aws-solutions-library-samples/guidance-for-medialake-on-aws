import { createFileRoute, Outlet } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';

export const Route = createFileRoute('/_layout/platform')({
  component: PlatformLayout,
});

function PlatformLayout() {
  return (
    <RequirePermission action="manage" subject="Platform">
      <Outlet />
    </RequirePermission>
  );
}
