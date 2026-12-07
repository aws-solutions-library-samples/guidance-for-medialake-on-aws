/**
 * `/platform/audit` — the cross-tenant audit view.
 *
 * Dual-mount of the same AuditLogViewer as Settings ▸ Activity. The component
 * self-adapts: a platform.audit holder gets the platform-scope toggle (and can
 * narrow to one tenant), so this platform entry point defaults an operator into
 * the cross-tenant surface. Tenant admins keep their own tenant-scoped view at
 * /settings/activity. Server-authorized either way.
 */

import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { AuditLogViewer } from '@/features/settings/audit/components/AuditLogViewer';

export const Route = createFileRoute('/_layout/platform/audit')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="view_audit" subject="AuditLog">
      <AuditLogViewer />
    </RequirePermission>
  );
}
