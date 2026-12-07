import { createFileRoute, Outlet } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';

export const Route = createFileRoute('/_layout/workflows/agents')({
  component: RouteComponent,
});

// Guard: `read Agent`. The API enforces it too.
function RouteComponent() {
  return (
    <RequirePermission action="read" subject="Agent">
      <Outlet />
    </RequirePermission>
  );
}
