import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { ActivityView } from '@/features/activity/components/ActivityView';

export const Route = createFileRoute('/_layout/settings/activity')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="list" subject="Activity">
      <ActivityView />
    </RequirePermission>
  );
}
