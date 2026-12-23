/**
 * Assign screen: give each Space to Teams and users.
 *
 * Route: /settings/spaces. Only with the `spaces` release flag on; off, it is "Page not found".
 */
import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { SpacesOnly } from '@/features/release-flags/SpacesOnly';
import { lazySpacesModule } from '@/features/release-flags/lazySpacesModule';

// Loaded on demand: with the flag off the screen's code is never requested.
const useAssignScreenModule = lazySpacesModule(
  () => import('@/features/settings/permissions/components/SpaceAssignScreen')
);

export const Route = createFileRoute('/_layout/settings/spaces')({
  component: RouteComponent,
});

// The page needs the permission routes it calls; the screen checks each of them (and the server
// checks them again). This guard only keeps people with no permissions access out of the shell.
function RouteComponent() {
  return (
    <SpacesOnly>
      <RequirePermission action="read" subject="Permission">
        <LoadedSpaceAssignScreen />
      </RequirePermission>
    </SpacesOnly>
  );
}

function LoadedSpaceAssignScreen() {
  const mod = useAssignScreenModule();
  if (!mod) return null;
  return <mod.SpaceAssignScreen />;
}
