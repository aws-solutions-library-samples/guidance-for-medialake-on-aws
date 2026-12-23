/**
 * After a tenant switch the landing rule is applied again: an open Space (or Console) that the
 * user can still open restarts at its root; one they can no longer open sends them to `/`;
 * a page under the shell bar alone stays. Nothing happens when the tenant does not change.
 */
import { act, render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

const { put } = vi.hoisted(() => ({ put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, put } };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('../registry', async (original) =>
  (await import('./fakeRegistry')).withFakeRegistry(await original<typeof import('../registry')>())
);

import { ActiveSpaceId } from '../components/ActiveSpaceId';
import { TenantSwitchLanding } from '../components/TenantSwitchLanding';

const LAST = 'me/spaces/shell/prefs/last-space';
let setUser: (u: MediaLakeUser) => void = () => undefined;

function user(tenantId: string, scopes: string[]): MediaLakeUser {
  return { userId: 'u1', tenantId, email: 'u@example.com', scopes };
}

function renderAt(path: string, first: MediaLakeUser, shown?: string) {
  function Host() {
    const [u, set] = useState(first);
    setUser = set;
    return (
      <QueryClientProvider client={new QueryClient()}>
        <UserContext.Provider value={u}>
          <TenantSwitchLanding />
          {/* What the Console frame does while its content is on screen. */}
          {shown ? (
            <ActiveSpaceId key={u.tenantId} id={shown}>
              {null}
            </ActiveSpaceId>
          ) : null}
        </UserContext.Provider>
      </QueryClientProvider>
    );
  }
  const root = createRootRoute({ component: Host });
  const any = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([any]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

const switchTo = async (next: MediaLakeUser) => {
  // The router mounts the host on the next tick; its setter is not there before.
  await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
  await act(async () => setUser(next));
  await act(async () => new Promise((resolve) => setTimeout(resolve, 150)));
};

beforeEach(() => {
  put.mockReset();
  put.mockResolvedValue({});
});

describe('after a tenant switch', () => {
  it('restarts an open Space at its root when the user can still open it', async () => {
    const router = renderAt('/s/agents/some-session', user('t1', ['*:*']));
    await switchTo(user('t2', ['spaces.agents:open']));
    expect(router.state.location.pathname).toMatch(/^\/s\/agents\/?$/);
    expect(put).toHaveBeenCalledWith(LAST, { value: 'agents' });
  });

  it('sends the user to / when they can no longer open the Space', async () => {
    const router = renderAt('/s/agents/some-session', user('t1', ['*:*']));
    await switchTo(user('t2', ['spaces.console:open']));
    expect(router.state.location.pathname).toBe('/');
    expect(put).not.toHaveBeenCalled();
  });

  it('does not let one Space open another after the switch', async () => {
    const router = renderAt('/s/agents/', user('t1', ['*:*']));
    await switchTo(user('t2', ['spaces.library:open']));
    expect(router.state.location.pathname).toBe('/');
  });

  it('restarts Console at its root from a deep Console route', async () => {
    const router = renderAt('/assets/abc', user('t1', ['*:*']));
    await switchTo(user('t2', ['spaces.console:open']));
    expect(router.state.location.pathname).toBe('/');
    expect(put).toHaveBeenCalledWith(LAST, { value: 'console' });
  });

  it('sends the user to / from a Console route they can no longer open', async () => {
    const router = renderAt('/assets/abc', user('t1', ['*:*']));
    await switchTo(user('t2', ['spaces.agents:open']));
    expect(router.state.location.pathname).toBe('/');
    expect(put).not.toHaveBeenCalled();
  });

  it('leaves a page under the shell bar alone where it is', async () => {
    const router = renderAt('/me', user('t1', ['*:*']));
    await switchTo(user('t2', []));
    expect(router.state.location.pathname).toBe('/me');
  });

  it('does nothing when the permissions change but the tenant does not', async () => {
    const router = renderAt('/s/agents/some-session', user('t1', ['*:*']));
    await switchTo(user('t1', ['spaces.agents:open']));
    expect(router.state.location.pathname).toBe('/s/agents/some-session');
  });

  // `/` is Console's address, but Console's content is only there when the landing rule says so.
  describe('on /', () => {
    it('while the landing rule waits, remembers nothing and moves nothing', async () => {
      const router = renderAt('/', user('t1', ['*:*']));
      await switchTo(user('t2', ['*:*']));
      expect(put).not.toHaveBeenCalled();
      expect(router.state.location.pathname).toBe('/');
    });

    it('while Console is shown, keeps Console as the last-used Space of the new tenant', async () => {
      const router = renderAt('/', user('t1', ['*:*']), 'console');
      await switchTo(user('t2', ['*:*']));
      expect(put).toHaveBeenCalledWith(LAST, { value: 'console' });
      expect(router.state.location.pathname).toBe('/');
    });

    it('while Console is shown, sends the user on when the new tenant does not open Console', async () => {
      const router = renderAt('/', user('t1', ['*:*']), 'console');
      await switchTo(user('t2', ['spaces.agents:open']));
      expect(put).not.toHaveBeenCalled();
      expect(router.state.location.pathname).toBe('/');
    });
  });

  describe('on /spaces', () => {
    it('stays on the launcher and remembers nothing', async () => {
      const router = renderAt('/spaces', user('t1', ['*:*']));
      await switchTo(user('t2', ['spaces.console:open']));
      expect(put).not.toHaveBeenCalled();
      expect(router.state.location.pathname).toBe('/spaces');
    });
  });
});
