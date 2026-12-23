/**
 * The Space frame: the shell top bar, the tenant banner, and the Space area below them. No
 * Console sidebar and no Console bar. The Space gets the full width and all the height below
 * the bar, and owns its own scrolling.
 *
 * The Space area reaches the bottom of the window: Help and the profile are in the top bar, so
 * nothing floats over a Space's corners.
 *
 * A Space that exports `fullHeight = true` draws its own `main` (`useFullHeightFrame`); its area
 * then has `role="none"`.
 *
 * Rendered by `AppLayout` for every path under `/s/`. It imports no Space and no registry:
 * the Space route component (`SpaceRoute`) loads Spaces lazily.
 */
import { Outlet, useLocation } from '@tanstack/react-router';
import { ShellChrome } from './ShellChrome';
import { SpaceNoAccess } from './SpaceScreens';
import { useFullHeightFrame } from '../frameRoom';
import { spaceIdFromPath } from '../paths';

export function SpaceFrame() {
  // `/s` and `/s/` name no Space: say "no access" rather than "page not found".
  const pathname = useLocation({ select: (l) => l.pathname });
  const namesASpace = spaceIdFromPath(pathname) !== null;
  const fullHeight = useFullHeightFrame();
  return (
    <ShellChrome testId="space-frame">
      {/* One element for both cases: a different tag would remount the Space when it claims the
          full height, and the claim would clear itself. A full-height Space draws its own `main`
          landmark, so this one gives up its role (`none`); `id` stays the skip link's target. */}
      <main
        id="main-content"
        tabIndex={-1}
        role={fullHeight ? 'none' : undefined}
        data-full-height={fullHeight ? '' : undefined}
        className="relative flex min-h-0 flex-1 flex-col overflow-hidden"
      >
        {namesASpace ? <Outlet /> : <SpaceNoAccess />}
      </main>
    </ShellChrome>
  );
}
