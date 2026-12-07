import { createFileRoute, Outlet, useLocation } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';

/**
 * Pages under /workflows that gate on their own subject instead of `Workflow`. AI Models
 * needs `read Model`, and the sidebar offers it on that alone; gating the section first
 * sent an Editor (models:read, no workflows:read) from that link to "Access Denied ...
 * this Workflow".
 */
const OWN_GATE = ['/workflows/ai-models'];

export const Route = createFileRoute('/_layout/workflows')({
  component: WorkflowsLayout,
});

function WorkflowsLayout() {
  const { pathname } = useLocation();
  if (OWN_GATE.some((p) => pathname === p || pathname.startsWith(`${p}/`))) return <Outlet />;
  return (
    <RequirePermission action="read" subject="Workflow">
      <Outlet />
    </RequirePermission>
  );
}
