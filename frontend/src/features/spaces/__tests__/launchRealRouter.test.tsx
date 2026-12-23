/**
 * A tile press with the REAL router, the REAL `AppLayout` frame switch, the REAL Launcher and the
 * REAL Space route, with the Space route's component code-split (as `autoCodeSplitting` builds
 * it) and the Space itself loaded lazily from the registry.
 *
 * Between the press and the Space's first paint the router already holds the new location while
 * the old match (the Launcher) is still the outlet. `AppLayout` picks the frame from the
 * location, so for that moment the Launcher is drawn again inside the Space's frame: a new
 * mount. The launch mark must live through that, until the Space's chat panel opens.
 */
import { act, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
} from '@tanstack/react-router';
import { useLayoutEffect, type ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k, currentLanguage: 'en' }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/me', () => ({ useProfile: () => ({ data: { displayName: 'Ada' } }) }));
// The providers around the frame and the bar inside it are not what this test is about.
vi.mock('@/shared/components/layout/AppShell', () => ({
  AppShell: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/spaces/components/ShellChrome', () => ({
  ShellChrome: ({ testId, children }: { testId: string; children: ReactNode }) => (
    <div data-testid={testId}>{children}</div>
  ),
}));
const { get, put, list } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), list: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});
vi.mock('@/features/chat/api/sessionsClient', async (original) => ({
  ...(await original<object>()),
  listServerSessions: list,
}));

/** What the Space's chat panel would see when it opens: the mark, at the Space's first paint. */
const seen = vi.hoisted(() => ({ marks: [] as (string | null)[] }));
/** When set, the Space route's code arrives only once the test lets it (no timing guess). */
const gate = vi.hoisted(() => ({ wait: null as null | Promise<void> }));
vi.mock('../registry', async (original) => {
  const actual = await original<typeof import('../registry')>();
  const { getChatState } = await import('@/features/chat/store/chatStore');
  function LibraryProbe() {
    useLayoutEffect(() => {
      seen.marks.push(getChatState().launchSpaceId);
    }, []);
    return <p>library space</p>;
  }
  const manifest = (id: string, name: string) => ({
    id,
    name,
    icon: 'LayoutGrid',
    description: 'd',
    version: '1.0.0',
    entry: 'src/index.tsx',
    scopes: [],
    handles: [],
    example: false,
    accent: 'teal',
    tagline: 't',
  });
  const later = <T,>(value: T) => new Promise<T>((r) => setTimeout(() => r(value), 30));
  return {
    ...actual,
    spaceRegistry: actual.createSpaceRegistry(
      {
        '/src/spaces/library/src/index.tsx': () => later({ default: LibraryProbe }),
        '/src/spaces/agents/src/index.tsx': () => later({ default: () => <p>agents space</p> }),
      } as never,
      {
        '/src/spaces/library/space-manifest.json': async () => manifest('library', 'Library'),
        '/src/spaces/agents/space-manifest.json': async () => manifest('agents', 'Agents'),
      } as never
    ),
  };
});

import { AppLayout } from '@/shared/components/layout/AppLayout';
import { Launcher } from '../components/Launcher';
import { SpaceRoute } from '../components/SpaceRoute';
import { resetSpaceLoads } from '../spaceLoads';
import { getChatState } from '@/features/chat/store/chatStore';
import { clearSpacesFlag, setSpacesFlag, WithSpacesFlag } from '@/test/spacesFlag';

// The launcher and the Space frames are the `spaces` flag's on side.
beforeEach(() => setSpacesFlag(true));
afterEach(clearSpacesFlag);

function renderApp() {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@e.com', scopes: ['*:*'] };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const root = createRootRoute({
    component: () => (
      <WithSpacesFlag>
        <QueryClientProvider client={client}>
          <UserContext.Provider value={user}>
            <AppLayout />
          </UserContext.Provider>
        </QueryClientProvider>
      </WithSpacesFlag>
    ),
  });
  const spaces = createRoute({ getParentRoute: () => root, path: '/spaces', component: Launcher });
  // Code-split like the build's route file: the component arrives a little later.
  function SpaceRouteComponent() {
    const { spaceId, _splat } = space.useParams();
    return <SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} />;
  }
  const space = createRoute({
    getParentRoute: () => root,
    path: '/s/$spaceId/$',
    component: lazyRouteComponent(
      () =>
        new Promise<{ default: typeof SpaceRouteComponent }>((r) => {
          const done = () => r({ default: SpaceRouteComponent });
          if (gate.wait) void gate.wait.then(done);
          else setTimeout(done, 30);
        })
    ),
  });
  const router = createRouter({
    routeTree: root.addChildren([spaces, space]),
    history: createMemoryHistory({ initialEntries: ['/spaces'] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  resetSpaceLoads();
  seen.marks = [];
  gate.wait = null;
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  get.mockResolvedValue({ data: {} });
  list.mockResolvedValue([]);
  getChatState().actions.clearLaunch();
});

describe('a tile press through the real router', () => {
  it("keeps the mark until the lazily loaded Space's first paint", async () => {
    const router = renderApp();
    // Find the tile outside `act`: the Spaces layout arrives through an effect, which an open
    // `act` scope would hold back until it closes.
    const tile = await screen.findByText('Library');
    await act(async () => tile.click());
    expect(await screen.findByText('library space', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(router.state.location.pathname).toMatch(/^\/s\/library\/?$/);
    expect(seen.marks).toEqual(['library']);
  });

  it('a press undone by an in-app way back to the launcher does not reach a later visit', async () => {
    let release = () => {};
    gate.wait = new Promise<void>((r) => (release = r));
    const router = renderApp();
    const tile = await screen.findByText('Library');
    await act(async () => tile.click());
    // The launcher is drawn again in the Space's frame while the Space's code loads.
    expect(screen.getByTestId('space-frame')).toContainElement(screen.getByTestId('launcher'));
    // Back to the launcher (the logo) before the Space's code has loaded.
    await act(async () => {
      await router.navigate({ to: '/spaces' });
    });
    await screen.findByTestId('launcher');
    gate.wait = null;
    release();
    await act(async () => {
      await router.navigate({ to: '/s/$spaceId/$', params: { spaceId: 'library', _splat: '' } });
    });
    expect(await screen.findByText('library space', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(seen.marks).toEqual([null]);
  });

  it('a press on another tile never reaches Library, even by a link after it', async () => {
    const router = renderApp();
    const tile = await screen.findByText('Agents');
    await act(async () => tile.click());
    expect(await screen.findByText('agents space', {}, { timeout: 3000 })).toBeInTheDocument();
    await act(async () => {
      await router.navigate({ to: '/s/$spaceId/$', params: { spaceId: 'library', _splat: '' } });
    });
    expect(await screen.findByText('library space', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(seen.marks).toEqual([null]);
  });
});
