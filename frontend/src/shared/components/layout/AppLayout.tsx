import { useLocation } from '@tanstack/react-router';
import { DefaultNotFoundComponent } from '@/shared/components/errors/DefaultNotFoundComponent';
// Leaf modules, not the `features/release-flags` barrel: AppLayout is shell code mounted on
// every page, and the barrel would pull the admin hooks into the shell (see
// routes/__tests__/eagerImportBoundary).
import { useLatchedReleaseFlag } from '@/features/release-flags/LatchedReleaseFlags';
import { lazySpacesModule } from '@/features/release-flags/lazySpacesModule';
import { ConsoleLayout } from './console/ConsoleLayout';
import { SPACES_ADDRESS } from './spacesAddress';

/** Only fetched when the `spaces` release flag is on: with it off no Spaces code is loaded. */
const useSpacesLayout = lazySpacesModule(() => import('./SpacesLayout'));

/**
 * The layout around every signed-in page: main's console layout while the `spaces` release
 * flag is off (the default), the Spaces layout while it is on.
 *
 * The choice is the flag as it was when the page loaded (`LatchedReleaseFlags`), so a flip made
 * while someone works changes nothing until their next page load. It sits above every Spaces
 * rule: with the flag off no `spaces.*` grant is read and nobody needs one.
 */
export function AppLayout() {
  const spaces = useLatchedReleaseFlag('spaces');
  if (!spaces) return <ConsoleSide />;
  return <SpacesSide />;
}

function ConsoleSide() {
  const pathname = useLocation({ select: (l) => l.pathname });
  // Main has no such address, and shows its "Page not found" with no layout around it.
  return SPACES_ADDRESS.test(pathname) ? <DefaultNotFoundComponent /> : <ConsoleLayout />;
}

function SpacesSide() {
  const mod = useSpacesLayout();
  if (!mod) return null;
  const SpacesLayout = mod.default;
  return <SpacesLayout />;
}
