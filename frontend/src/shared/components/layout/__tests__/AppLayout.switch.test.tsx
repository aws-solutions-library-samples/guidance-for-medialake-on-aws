/**
 * AppLayout is a switch on the `spaces` release flag, read once per page load.
 *
 *   off (default): main's console layout. No Spaces module is loaded, no `spaces.*` grant is
 *                  read, and nobody is sent to `/spaces` or a Space. A Viewer (who holds only
 *                  `spaces.library:open`) gets the console like everyone else.
 *   on:            the Spaces layout, fetched on demand.
 */
import { render, screen } from '@testing-library/react';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

// Module factories run when the module is first imported, so a spy here shows whether the
// Spaces layout chunk was ever requested.
const loaded = vi.hoisted(() => ({ spacesLayout: vi.fn() }));

vi.mock('@/shared/components/layout/console/ConsoleLayout', () => ({
  ConsoleLayout: () => (
    <div data-testid="console-layout">
      <Outlet />
    </div>
  ),
}));
vi.mock('@/shared/components/layout/SpacesLayout', () => {
  loaded.spacesLayout();
  return { default: () => <div data-testid="spaces-layout" /> };
});

import { AppLayout } from '@/shared/components/layout/AppLayout';
import { SPACES_ADDRESS } from '@/shared/components/layout/spacesAddress';
import { clearSpacesFlag, setSpacesFlag, WithSpacesFlag } from '@/test/spacesFlag';

const grantReads = vi.fn();

function userWith(scopes: string[]): MediaLakeUser {
  const user = { userId: 'u1', tenantId: 't1', email: 'u@e.com' } as MediaLakeUser;
  Object.defineProperty(user, 'scopes', {
    get() {
      grantReads();
      return scopes;
    },
  });
  return user;
}

function renderAt(path: string, user: MediaLakeUser, page: ReactNode = <p>home page</p>) {
  const root = createRootRoute({
    component: () => (
      <WithSpacesFlag>
        <UserContext.Provider value={user}>
          <AppLayout />
        </UserContext.Provider>
      </WithSpacesFlag>
    ),
  });
  const any = createRoute({ getParentRoute: () => root, path: '$', component: () => page });
  const index = createRoute({ getParentRoute: () => root, path: '/', component: () => page });
  const router = createRouter({
    routeTree: root.addChildren([index, any]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  loaded.spacesLayout.mockClear();
  grantReads.mockClear();
});
afterEach(clearSpacesFlag);

describe('AppLayout with the flag off', () => {
  beforeEach(() => setSpacesFlag(false));

  it.each([
    ['a Viewer, who holds only spaces.library:open', ['spaces.library:open']],
    ['an Editor', ['assets:read', 'spaces.agents:open', 'spaces.console:open']],
    ['a custom role with no Spaces grant', ['assets:read']],
    ['a user with no scope at all', []],
  ])('draws the console layout for %s', async (_who, scopes) => {
    const router = renderAt('/', userWith(scopes));
    expect(await screen.findByTestId('console-layout')).toBeInTheDocument();
    expect(screen.getByText('home page')).toBeInTheDocument();
    expect(screen.queryByTestId('spaces-layout')).toBeNull();
    // `/` stays the console home: no redirect to /spaces or a Space.
    expect(router.state.location.pathname).toBe('/');
  });

  // Main has no Space address: it shows "Page not found" with no layout around it, so with the
  // flag off the switch draws that alone, not the console chrome around it.
  it.each([
    '/s',
    '/s/',
    '/s/library/x',
    '/s/agents/',
    '/S/agents',
    '/spaces',
    '/spaces/',
    '/SPACES',
    // Below /spaces: on main nothing matches, so the bare "Page not found" (helper find 2).
    '/spaces/x',
    '/spaces//',
  ])('%s shows "Page not found" and no layout', async (path) => {
    const router = renderAt(path, userWith(['spaces.library:open', 'spaces.console:open']));
    expect(await screen.findByRole('heading', { name: /page not found/i })).toBeInTheDocument();
    expect(screen.queryByTestId('console-layout')).toBeNull();
    expect(screen.queryByTestId('spaces-layout')).toBeNull();
    expect(router.state.location.pathname.toLowerCase()).toBe(path.toLowerCase());
    expect(loaded.spacesLayout).not.toHaveBeenCalled();
  });

  // Main draws an unknown /settings/... address inside the console (BD1), so /settings/spaces
  // keeps the console layout; its route then shows "Page not found" in the outlet.
  it.each(['/settings/spaces', '/settings/spaces/', '/settings//spaces'])(
    '%s keeps the console layout',
    async (path) => {
      renderAt(path, userWith(['spaces.library:open', 'spaces.console:open']));
      expect(await screen.findByTestId('console-layout')).toBeInTheDocument();
      expect(loaded.spacesLayout).not.toHaveBeenCalled();
    }
  );

  it.each(['/settings', '/settings/users', '/search', '/sx', '/spacesx', '/assets/abc'])(
    '%s is not a Space address: the console layout draws',
    async (path) => {
      renderAt(path, userWith([]));
      expect(await screen.findByTestId('console-layout')).toBeInTheDocument();
    }
  );

  it('matches exactly the Space addresses of the route tree', async () => {
    const { readFileSync } = await import('node:fs');
    const { dirname, join } = await import('node:path');
    const { fileURLToPath } = await import('node:url');
    const here = dirname(fileURLToPath(import.meta.url));
    const tree = readFileSync(join(here, '../../../../routeTree.gen.ts'), 'utf8');
    const block = tree.slice(tree.indexOf('interface FileRoutesByFullPath'));
    const full = block.slice(0, block.indexOf('}'));
    const paths = [...full.matchAll(/^\s+'(\/[^']*)': typeof /gm)].map((m) => m[1]);
    expect(paths.length).toBeGreaterThan(50);
    const isSpaceRoute = (p: string) => /^\/(s|spaces)(\/|$)/.test(p) || p === '/settings/spaces';
    const spaceRoutes = paths.filter(isSpaceRoute);
    expect(spaceRoutes.sort()).toEqual(['/s/$spaceId/$', '/settings/spaces', '/spaces']);
    // The bare-page list is every Space route except /settings/spaces, which main draws inside
    // the console (BD1).
    for (const p of paths) {
      const concrete = p.replace(/\$/g, 'x');
      expect(SPACES_ADDRESS.test(concrete), p).toBe(isSpaceRoute(p) && p !== '/settings/spaces');
    }
  });

  it('never requests the Spaces layout module and reads no grant', async () => {
    renderAt('/assets', userWith(['spaces.library:open']));
    expect(await screen.findByTestId('console-layout')).toBeInTheDocument();
    expect(loaded.spacesLayout).not.toHaveBeenCalled();
    expect(grantReads).not.toHaveBeenCalled();
  });
});

describe('AppLayout with the flag on', () => {
  beforeEach(() => setSpacesFlag(true));

  it('draws the Spaces layout, fetched on demand', async () => {
    renderAt('/', userWith(['spaces.library:open']));
    expect(await screen.findByTestId('spaces-layout')).toBeInTheDocument();
    expect(screen.queryByTestId('console-layout')).toBeNull();
    expect(loaded.spacesLayout).toHaveBeenCalledTimes(1);
  });
});
