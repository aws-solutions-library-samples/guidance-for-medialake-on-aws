import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { AuditLogViewer } from '@/features/settings/audit/components/AuditLogViewer';

export const Route = createFileRoute('/_layout/settings/activity')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="view_audit" subject="AuditLog">
      <AuditLogViewer />
    </RequirePermission>
  );
}
