import { createFileRoute, Outlet } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';

// The skills layout; the list and the detail are its children.
export const Route = createFileRoute('/_layout/workflows/skills')({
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
