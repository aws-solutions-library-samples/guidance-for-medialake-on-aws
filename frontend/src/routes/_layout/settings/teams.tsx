import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { TeamsPage } from '@/features/settings/teams/TeamsPage';

export const Route = createFileRoute('/_layout/settings/teams')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="read" subject="Team">
      <TeamsPage />
    </RequirePermission>
  );
}
