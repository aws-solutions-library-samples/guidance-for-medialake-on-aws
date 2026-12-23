/**
 * Console's gate and the landing rule at `/`, with the real registry (Agents and Console),
 * the real preference hooks and the real entry check. Only the HTTP client and Console's
 * heavy frame are replaced.
 *
 * - Console's routes open for `spaces.console:open` and nobody else.
 * - `/` follows the landing rule and never redirects back to itself.
 * - Console holds the Space id `console` while it is open.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  useLocation,
} from '@tanstack/react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/shared/components/layout/ConsoleFrame', () => ({
  ConsoleFrame: () => <div data-testid="console-frame" />,
}));
vi.mock('../components/ShellFrame', () => ({
  ShellFrame: ({ children }: { children?: React.ReactNode }) => (
    <div data-testid="shell-frame">{children}</div>
  ),
}));

vi.mock('../registry', async (original) =>
  (await import('./fakeRegistry')).withFakeRegistry(await original<typeof import('../registry')>())
);

import { ApiError } from '@/shared/api';
import { getActiveSpaceId } from '@/shared/api/activeSpace';
import { ConsoleGate } from '../components/ConsoleGate';
import { frameFor } from '../paths';

const LAST_SPACE_PATH = 'me/spaces/shell/prefs/last-space';

function lastUsed(value: string | 'absent' | 'error') {
  get.mockImplementation(async (path: string) => {
    if (path !== LAST_SPACE_PATH) throw new Error(`unexpected GET ${path}`);
    if (value === 'absent') {
      throw new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never);
    }
    if (value === 'error') {
      throw new ApiError({ status: 500, error: { code: 'INTERNAL', message: 'x' } } as never);
    }
    return { data: { value } };
  });
}

function renderAt(path: string, scopes: string[]) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // As `AppLayout` does: the gate frames only the paths that are Console's.
  function Host() {
    const inConsoleFrame = useLocation({ select: (l) => frameFor(l.pathname) === 'console' });
    return (
      <QueryClientProvider client={client}>
        <UserContext.Provider value={user}>
          {inConsoleFrame ? <ConsoleGate /> : null}
        </UserContext.Provider>
      </QueryClientProvider>
    );
  }
  const root = createRootRoute({ component: Host });
  // Where the redirects land: the gate renders nothing there.
  const anywhere = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([anywhere]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  const view = render(<RouterProvider router={router} />);
  return { router, ...view };
}

const settle = () => act(async () => new Promise((resolve) => setTimeout(resolve, 100)));

beforeEach(() => {
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  lastUsed('absent');
});

describe('the landing rule at /', () => {
  it('no openable Space: the "no Spaces assigned" screen, under the shell bar alone', async () => {
    renderAt('/', []);
    expect(await screen.findByText('SPACES.EMPTY_TITLE')).toBeInTheDocument();
    expect(screen.queryByTestId('console-frame')).toBeNull();
  });

  it("another Space's entry permission opens nothing here: still no Spaces assigned", async () => {
    renderAt('/', ['spaces.library:open']);
    expect(await screen.findByText('SPACES.EMPTY_TITLE')).toBeInTheDocument();
  });

  it('one openable Space, Console: straight into Console', async () => {
    const { router } = renderAt('/', ['spaces.console:open']);
    expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  it('one openable Space, Agents: straight into Agents', async () => {
    const { router } = renderAt('/', ['spaces.agents:open']);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/s\/agents\/?$/));
    expect(screen.queryByTestId('console-frame')).toBeNull();
  });

  it('several, nothing used yet: the launcher', async () => {
    const { router } = renderAt('/', ['*:*']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/spaces'));
  });

  it('several, last used Agents: Agents', async () => {
    lastUsed('agents');
    const { router } = renderAt('/', ['*:*']);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/s\/agents\/?$/));
  });

  it("several, last used Console: Console's home, with no redirect", async () => {
    lastUsed('console');
    const { router } = renderAt('/', ['*:*']);
    expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/');
  });

  it('several, last used a Space the user cannot open: the launcher', async () => {
    lastUsed('library');
    const { router } = renderAt('/', ['*:*']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/spaces'));
  });

  it('several, the last-used read fails: the launcher, not a stuck screen', async () => {
    lastUsed('error');
    const { router } = renderAt('/', ['*:*']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/spaces'));
  });

  it('waits for the last-used read before it chooses, and shows a busy state meanwhile', async () => {
    get.mockReturnValue(new Promise(() => {}));
    const { router, container } = renderAt('/', ['*:*']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/'));
    expect(container.querySelector('[aria-busy="true"]')).not.toBeNull();
  });

  it.each([
    ['no Space', []],
    ['Console only', ['spaces.console:open']],
    ['Agents only', ['spaces.agents:open']],
    ['both, nothing used', ['*:*']],
  ])(
    'never loops for a user with %s: the history ends in at most one redirect',
    async (_n, scopes) => {
      const { router } = renderAt('/', scopes);
      await settle();
      await settle();
      expect(router.history.length).toBeLessThanOrEqual(2);
    }
  );
});

describe('the redirects from /', () => {
  it.each([
    ['to the launcher', ['*:*'], 'absent', /^\/spaces$/],
    ['to the last-used Space', ['*:*'], 'agents', /^\/s\/agents\/?$/],
    ['to the only Space', ['spaces.agents:open'], 'absent', /^\/s\/agents\/?$/],
  ])(
    'go %s and replace the history entry, so Back does not bounce',
    async (_n, scopes, last, target) => {
      lastUsed(last as 'absent' | 'agents');
      const { router } = renderAt('/', scopes);
      await waitFor(() => expect(router.state.location.pathname).toMatch(target));
      expect(router.history.length).toBe(1);
      act(() => router.history.back());
      await settle();
      expect(router.state.location.pathname).toMatch(target);
    }
  );
});

describe('Console as the last-used Space only when its content is shown', () => {
  it('is not written while the landing rule waits', async () => {
    get.mockReturnValue(new Promise(() => {}));
    renderAt('/', ['*:*']);
    await settle();
    expect(put).not.toHaveBeenCalled();
  });

  it.each([
    ['redirects to the launcher', ['*:*'], 'absent'],
    ['redirects to another Space', ['*:*'], 'agents'],
    ['redirects to the only other Space', ['spaces.agents:open'], 'absent'],
    ['shows "no Spaces assigned"', [], 'absent'],
  ])('is not written when the landing rule %s', async (_n, scopes, last) => {
    lastUsed(last as 'absent' | 'agents');
    renderAt('/', scopes);
    await settle();
    expect(put).not.toHaveBeenCalledWith(LAST_SPACE_PATH, { value: 'console' });
  });

  it('is not written on the "no access" screen', async () => {
    renderAt('/assets', ['spaces.agents:open']);
    await screen.findByText('SPACES.NO_ACCESS_TITLE');
    await settle();
    expect(put).not.toHaveBeenCalled();
  });
});

describe("Console's gate on the other root routes", () => {
  it('opens Console routes for a holder of spaces.console:open', async () => {
    renderAt('/assets', ['spaces.console:open']);
    expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
  });

  it('opens them for the tenant wildcard', async () => {
    renderAt('/settings/users', ['*:*']);
    expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
  });

  it.each([
    ['Agents', ['spaces.agents:open']],
    ['Library', ['spaces.library:open']],
    ['the platform wildcard alone', ['platform.*:*']],
    ['other actions on Console', ['spaces.console:read']],
    ['no permission', []],
  ])('shows "no access" to a user holding only %s, and does not redirect', async (_n, scopes) => {
    const { router } = renderAt('/assets/abc', scopes);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(screen.queryByTestId('console-frame')).toBeNull();
    expect(router.state.location.pathname).toBe('/assets/abc');
  });
});

describe('Console as the open Space', () => {
  it('holds the Space id `console` while it is on screen, and clears it after', async () => {
    const { unmount } = renderAt('/assets', ['spaces.console:open']);
    await screen.findByTestId('console-frame');
    expect(getActiveSpaceId()).toBe('console');
    unmount();
    expect(getActiveSpaceId()).toBeNull();
  });

  it('holds no Space id on the "no access" screen', async () => {
    renderAt('/assets', ['spaces.agents:open']);
    await screen.findByText('SPACES.NO_ACCESS_TITLE');
    expect(getActiveSpaceId()).toBeNull();
  });

  it('is remembered as the last-used Space, so the Console tile (which opens /) lands there', async () => {
    lastUsed('agents');
    renderAt('/assets', ['*:*']);
    await screen.findByTestId('console-frame');
    await settle();
    expect(put).toHaveBeenCalledWith(LAST_SPACE_PATH, { value: 'console' });
  });
});
