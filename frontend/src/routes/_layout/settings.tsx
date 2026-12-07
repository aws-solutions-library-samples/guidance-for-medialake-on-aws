import { createFileRoute, Outlet } from '@tanstack/react-router';

export const Route = createFileRoute('/_layout/settings')({
  component: SettingsLayout,
});

function SettingsLayout() {
  // No umbrella permission gate here: authorization is per-resource and every
  // settings subpage carries its own precise RequirePermission mirror of the
  // backend route permission (teams -> read Team, connectors -> list
  // Connector, ...). Gating the whole area on `settings:read` over-blocked
  // relative to the backend — no system permission set grants `settings:read`,
  // so a system-viewer holding teams:read could never reach /settings/teams.
  // The backend authorizer remains the sole enforcement boundary regardless.
  return <Outlet />;
}
