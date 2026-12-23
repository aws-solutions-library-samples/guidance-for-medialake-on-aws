import { createFileRoute } from '@tanstack/react-router';
import { SpacesOnly } from '@/features/release-flags/SpacesOnly';
import { lazySpacesModule } from '@/features/release-flags/lazySpacesModule';

// Loaded on demand: with the `spaces` release flag off the launcher's code is never requested.
const useLauncherModule = lazySpacesModule(() => import('@/features/spaces/components/Launcher'));

// The launcher: every Space the user can open. Under the shell bar alone, open to every signed-in
// user (it lists only what they can open). `?view=sessions` shows every session instead of the
// tiles; it is the same path, so the frame, the route tree and the path list stay as they are.
// Only with the `spaces` release flag on; off, it is "Page not found".
export const Route = createFileRoute('/_layout/spaces')({
  validateSearch: (search: Record<string, unknown>): { view?: 'sessions' } =>
    search.view === 'sessions' ? { view: 'sessions' } : {},
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <SpacesOnly>
      <LoadedLauncher />
    </SpacesOnly>
  );
}

function LoadedLauncher() {
  const mod = useLauncherModule();
  if (!mod) return null;
  return <mod.Launcher />;
}
