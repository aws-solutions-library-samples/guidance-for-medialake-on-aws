/**
 * `/platform/activity` — the cross-tenant activity view.
 *
 * Dual-mount of the same ActivityView as Settings ▸ Activity. The component
 * self-adapts: a platform.activity holder gets the platform-scope toggle (and
 * can narrow to one tenant), so this platform entry point defaults an operator
 * into the cross-tenant surface. Tenant admins keep their own tenant-scoped
 * view at /settings/activity. Server-authorized either way.
 */

import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { ActivityView } from '@/features/activity/components/ActivityView';

export const Route = createFileRoute('/_layout/platform/activity')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="list" subject="PlatformActivity">
      <ActivityView defaultPlatformScope />
    </RequirePermission>
  );
}
