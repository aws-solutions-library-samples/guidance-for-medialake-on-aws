import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { UsersPage } from '@/features/users';

export const Route = createFileRoute('/_layout/settings/users')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    // users:list is what the page's list call needs; users:read alone rendered
    // the page chrome around a load error.
    <RequirePermission action="list" subject="User">
      <UsersPage />
    </RequirePermission>
  );
}
