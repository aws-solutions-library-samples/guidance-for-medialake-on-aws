/**
 * Library and the resolver, through the real registry (the generated copy of
 * `extensions/spaces/`), the real Space route, Space frame and Console gate, the real path map
 * and the real preference hooks. Only the HTTP client, the heavy page bodies and the
 * panels are replaced. The page stubs draw the same kinds of link the real pages do (a `Link`
 * with a Console route and params, a `useNavigate` call, the page's own `navigate` prop).
 *
 * - A Viewer goes search, asset, asset detail, collection, entity and back, and never reaches
 *   Console's gate.
 * - The resolver: Library only, Console only, both with and without a last-used Space, and a
 *   link into a Space the user cannot open. Search parameters survive.
 * - The missing-scope notice shows only on a page that depends on the missing scope.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
import { Link, useNavigate } from '@/shared/components/navigation/spaceLinks';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: { scopes?: string }) => (o?.scopes ? `${k} ${o.scopes}` : k),
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/config/api/configHooks', () => ({
  useMyTenants: () => ({ data: [] }),
  useActiveTenant: () => ({ data: { tenantId: 't1', name: 'Example News', role: 'admin' } }),
}));
vi.mock('@/features/notifications/components/NotificationBell', () => ({
  NotificationBell: () => <button type="button">bell</button>,
}));
// The profile in the bar needs the whole app (sign-in, profile); a stand-in is enough here.
vi.mock('@/features/spaces/components/ProfileButton', () => ({
  ProfileButton: () => <div data-testid="profile-button" />,
}));
vi.mock('@/features/tenants/components/TenantContextBanner', () => ({
  TenantContextBanner: () => null,
}));
vi.mock('@/features/config/components/TenantSwitcher', () => ({ TenantSwitcher: () => null }));
vi.mock('@/features/config/hooks/useTenantBranding', () => ({
  useTenantBranding: () => undefined,
}));
vi.mock('@/features/chat', async (original) => ({
  ...(await original<object>()),
  ChatPanel: () => <aside data-testid="chat-panel" />,
}));
vi.mock('@/features/asset-bin', async (original) => ({
  ...(await original<object>()),
  AssetBinPanel: () => <aside data-testid="bin-panel" />,
}));
vi.mock('@/shared/components/layout/ConsoleFrame', () => ({
  ConsoleFrame: () => <div data-testid="console-frame" />,
}));
vi.mock('../components/ShellFrame', () => ({
  ShellFrame: ({ children }: { children?: React.ReactNode }) => (
    <div data-testid="shell-frame">{children}</div>
  ),
}));

// The pages: the same kinds of call as the real ones, nothing else.
vi.mock('@/features/search/pages/SearchPage', () => ({
  SearchPage: ({
    urlState,
    navigate,
  }: {
    urlState: { q?: string };
    navigate: (o: { search: (p: object) => object }) => void;
  }) => {
    const go = useNavigate();
    return (
      <div data-testid="search-page">
        q={urlState.q ?? ''}
        <Link to="/assets/$assetId" params={{ assetId: 'a1' }}>
          open a1
        </Link>
        <button
          type="button"
          onClick={() =>
            void go({ to: '/metadata/entities/$entityId', params: { entityId: 'e1' } })
          }
        >
          open e1
        </button>
        <button type="button" onClick={() => navigate({ search: (p) => ({ ...p, q: 'dogs' }) })}>
          refine
        </button>
      </div>
    );
  },
}));
vi.mock('@/features/assets/pages/AssetsPage', () => ({
  AssetsPage: () => <div data-testid="assets-page" />,
}));
vi.mock('@/features/asset-detail/pages/AssetDetailRoutePage', () => ({
  AssetDetailRoutePage: ({ assetId }: { assetId: string }) => (
    <div data-testid="asset-page">
      asset {assetId}
      <Link to="/search" search={{ q: 'back' } as never}>
        back to search
      </Link>
      <Link to="/collections/$collectionId" params={{ collectionId: 'c1' }}>
        open c1
      </Link>
    </div>
  ),
}));
vi.mock('@/features/collections/pages/AllCollectionsPage', () => ({
  AllCollectionsPage: () => <div data-testid="collections-page" />,
}));
vi.mock('@/features/collections/CollectionDetailRoute', () => ({
  CollectionDetailRoute: ({ collectionId }: { collectionId: string }) => (
    <div data-testid="collection-page">
      collection {collectionId}
      <Link to="/metadata/entities/$entityId" params={{ entityId: 'e1' }}>
        open entity e1
      </Link>
    </div>
  ),
}));
vi.mock('@/features/entities/pages/EntitiesPage', () => ({
  EntitiesPage: () => <div data-testid="entities-page" />,
}));
vi.mock('@/features/entities', async (original) => ({
  ...(await original<object>()),
  EntityViewRoute: ({ entityId }: { entityId: string }) => (
    <div data-testid="entity-page">
      entity {entityId}
      <Link to="/assets">all assets</Link>
    </div>
  ),
}));

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});

import { ApiError } from '@/shared/api';
import { useFrontendToolRegistry } from '@/features/chat/runtime/frontendToolRegistry';
import { spaceRegistry as realRegistry } from '../registry';
import { resourceFromRootPath, resourceHref } from '../resource';
import { SpaceFrame } from '../components/SpaceFrame';
import { SpaceRoute } from '../components/SpaceRoute';
import { ConsoleGate } from '../components/ConsoleGate';
import { frameFor } from '../paths';
import { resetSpaceLoads } from '../spaceLoads';
import { spaceRegistry } from '../registry';

const LAST_SPACE_PATH = 'me/spaces/shell/prefs/last-space';
const SLOW = { timeout: 30_000 };

function lastUsed(value: string | 'absent') {
  get.mockImplementation(async (path: string) => {
    if (path !== LAST_SPACE_PATH) throw new Error(`unexpected GET ${path}`);
    if (value === 'absent') {
      throw new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never);
    }
    return { data: { value } };
  });
}

const VIEWER = [
  'spaces.library:open',
  'assets:read',
  'search:read',
  'collections:read',
  'entities:read',
];

function renderAt(path: string, scopes: string[]) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  function Frame() {
    const frame = useLocation({ select: (l) => frameFor(l.pathname) });
    return (
      <QueryClientProvider client={client}>
        <UserContext.Provider value={user}>
          {frame === 'space' ? <SpaceFrame /> : <ConsoleGate />}
        </UserContext.Provider>
      </QueryClientProvider>
    );
  }
  const root = createRootRoute({ component: Frame });
  const space = createRoute({
    getParentRoute: () => root,
    path: '/s/$spaceId/$',
    component: function SpaceRouteComponent() {
      const { spaceId, _splat } = space.useParams();
      return <SpaceRoute spaceId={spaceId} subpath={_splat ?? ''} registry={spaceRegistry} />;
    },
  });
  // Console's own routes (the frame is mocked): where a resolved Console link ends.
  const anywhere = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([space, anywhere]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

const CONSOLE_ADDRESS = /^\/(search|assets|collections|metadata|settings|workflows)(\/|$|\?)/;
const consoleLinks = () =>
  [...document.querySelectorAll('a[href]')]
    .map((a) => a.getAttribute('href') ?? '')
    .filter((href) => CONSOLE_ADDRESS.test(href));

beforeEach(() => {
  resetSpaceLoads();
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  lastUsed('absent');
});

describe('a Viewer in Library', () => {
  it('lands on search from /s/library/ and never meets Console', async () => {
    const router = renderAt('/s/library/', VIEWER);
    expect(await screen.findByTestId('search-page', {}, SLOW)).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/s/library/search');
    expect(screen.getByTestId('chat-panel')).toBeInTheDocument();
    expect(screen.getByTestId('bin-panel')).toBeInTheDocument();
    expect(consoleLinks()).toEqual([]);
    expect(screen.queryByTestId('console-frame')).toBeNull();
    expect(screen.queryByText('SPACES.NO_ACCESS_TITLE')).toBeNull();
  }, 60_000);

  it('goes search, asset, collection, entity, assets list and back, on Library addresses only', async () => {
    const router = renderAt('/s/library/search?q=cats', VIEWER);
    const path = () => router.state.location.pathname;
    expect(await screen.findByText('q=cats', { exact: false }, SLOW)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('link', { name: 'open a1' }));
    expect(await screen.findByTestId('asset-page')).toBeInTheDocument();
    expect(path()).toBe('/s/library/assets/a1');
    expect(consoleLinks()).toEqual([]);

    fireEvent.click(screen.getByRole('link', { name: 'open c1' }));
    expect(await screen.findByTestId('collection-page')).toBeInTheDocument();
    expect(path()).toBe('/s/library/collections/c1');

    fireEvent.click(screen.getByRole('link', { name: 'open entity e1' }));
    expect(await screen.findByTestId('entity-page')).toBeInTheDocument();
    expect(path()).toBe('/s/library/entities/e1');

    fireEvent.click(screen.getByRole('link', { name: 'all assets' }));
    expect(await screen.findByTestId('assets-page')).toBeInTheDocument();
    expect(path()).toBe('/s/library/assets');

    // The page nav, back to search, and an asset's own link back with its search kept.
    fireEvent.click(screen.getByRole('link', { name: 'Search' }));
    expect(await screen.findByTestId('search-page')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('link', { name: 'open a1' }));
    await screen.findByTestId('asset-page');
    fireEvent.click(screen.getByRole('link', { name: 'back to search' }));
    await screen.findByTestId('search-page');
    expect(path()).toBe('/s/library/search');
    expect(router.state.location.search).toEqual({ q: 'back' });
    expect(screen.queryByTestId('console-frame')).toBeNull();
    expect(screen.queryByText('SPACES.NO_ACCESS_TITLE')).toBeNull();
  }, 90_000);

  it('a navigate call (not a link) lands on a Library address too', async () => {
    const router = renderAt('/s/library/search', VIEWER);
    fireEvent.click(await screen.findByRole('button', { name: 'open e1' }, SLOW));
    expect(await screen.findByTestId('entity-page')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/s/library/entities/e1');
  }, 60_000);

  it("the page's own navigate writes the search on the Library address", async () => {
    const router = renderAt('/s/library/search?q=cats', VIEWER);
    fireEvent.click(await screen.findByRole('button', { name: 'refine' }, SLOW));
    await waitFor(() => expect(router.state.location.search).toEqual({ q: 'dogs' }));
    expect(router.state.location.pathname).toBe('/s/library/search');
  }, 60_000);

  it('a path Library does not have says so under the nav', async () => {
    renderAt('/s/library/settings', VIEWER);
    expect(
      await screen.findByText('This page is not in the Library.', {}, SLOW)
    ).toBeInTheDocument();
  }, 60_000);
});

describe('the missing-scope notice is per page', () => {
  const without = (scope: string) => VIEWER.filter((s) => s !== scope);

  it('a page that needs the missing scope shows the notice naming it', async () => {
    renderAt('/s/library/entities/e1', without('entities:read'));
    const notice = await screen.findByTestId('space-missing-scopes', {}, SLOW);
    expect(notice).toBeInTheDocument();
    expect(screen.getByText(/entities:read/)).toBeInTheDocument();
  }, 60_000);

  it('a page that does not need it shows none', async () => {
    renderAt('/s/library/search', without('entities:read'));
    await screen.findByTestId('search-page', {}, SLOW);
    expect(screen.queryByTestId('space-missing-scopes')).toBeNull();
  }, 60_000);

  it('a user missing nothing sees no notice on any page', async () => {
    renderAt('/s/library/entities/e1', VIEWER);
    await screen.findByTestId('entity-page', {}, SLOW);
    expect(screen.queryByTestId('space-missing-scopes')).toBeNull();
  }, 60_000);

  it('names only the scopes that page needs', async () => {
    renderAt(
      '/s/library/collections',
      without('entities:read').filter((s) => s !== 'collections:read')
    );
    const notice = await screen.findByTestId('space-missing-scopes', {}, SLOW);
    expect(notice.textContent).toContain('collections:read');
    expect(notice.textContent).not.toContain('entities:read');
  }, 60_000);
});

describe('the resolver, for a root resource link', () => {
  const settle = () => act(async () => new Promise((resolve) => setTimeout(resolve, 150)));

  it('Library only: an asset link opens in Library, search kept', async () => {
    const router = renderAt('/assets/a1?t=42&rep=r1', VIEWER);
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/library/assets/a1'), SLOW);
    expect(router.state.location.search).toEqual({ t: 42, rep: 'r1' });
    expect(await screen.findByTestId('asset-page', {}, SLOW)).toBeInTheDocument();
    expect(screen.queryByTestId('console-frame')).toBeNull();
  }, 60_000);

  it.each([
    ['/collections/c1', '/s/library/collections/c1'],
    ['/metadata/entities/e1', '/s/library/entities/e1'],
  ])(
    'Library only: %s opens at %s',
    async (from, to) => {
      const router = renderAt(from, VIEWER);
      await waitFor(() => expect(router.state.location.pathname).toBe(to), SLOW);
    },
    60_000
  );

  it('Console only: the asset link stays in Console', async () => {
    const router = renderAt('/assets/a1?t=42', ['spaces.console:open']);
    expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/assets/a1');
  });

  it('Console only: an entity link stays in Console', async () => {
    const router = renderAt('/metadata/entities/e1', ['spaces.console:open']);
    expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/metadata/entities/e1');
  });

  it('both, nothing used yet: Library', async () => {
    const router = renderAt('/assets/a1', [...VIEWER, 'spaces.console:open']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/library/assets/a1'), SLOW);
  }, 60_000);

  it('both, last used Console: Console', async () => {
    lastUsed('console');
    const router = renderAt('/assets/a1', [...VIEWER, 'spaces.console:open']);
    expect(await screen.findByTestId('console-frame')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/assets/a1');
  });

  it('both, last used Library: Library', async () => {
    lastUsed('library');
    const router = renderAt('/assets/a1', [...VIEWER, 'spaces.console:open']);
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/library/assets/a1'), SLOW);
  }, 60_000);

  it('a user who can open nothing that handles it: no access, no redirect', async () => {
    const router = renderAt('/assets/a1', ['spaces.agents:open']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    await settle();
    expect(router.state.location.pathname).toBe('/assets/a1');
  });

  it('pages that are not resources are untouched: /assets stays Console, gated', async () => {
    const router = renderAt('/assets', VIEWER);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/assets');
  });
});

describe('a link into a Space the user cannot open', () => {
  it('a resource link resolves like a root link', async () => {
    const router = renderAt('/s/starter/assets/a1?t=3', VIEWER);
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/library/assets/a1'), SLOW);
    expect(router.state.location.search).toEqual({ t: 3 });
  }, 60_000);

  it('an unknown Space id too', async () => {
    const router = renderAt('/s/nope/collections/c1', VIEWER);
    await waitFor(
      () => expect(router.state.location.pathname).toBe('/s/library/collections/c1'),
      SLOW
    );
  }, 60_000);

  it('a user with nothing that handles it sees no access', async () => {
    renderAt('/s/starter/assets/a1', ['spaces.agents:open']);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
  });

  it('any other link into it is no access', async () => {
    const router = renderAt('/s/starter/anything', VIEWER);
    expect(await screen.findByText('SPACES.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/s/starter/anything');
  });
});

describe('ids that the address encodes', () => {
  it.each([
    ['a%2Fb', 'a/b'],
    ['a%25b', 'a%b'],
    ['a%20b', 'a b'],
    ['%C3%A9x', 'éx'],
    ['a%2520b', 'a%20b'],
  ])(
    'a root link with %s opens that asset in Library',
    async (raw, id) => {
      const router = renderAt(`/assets/${raw}`, VIEWER);
      expect(await screen.findByTestId('asset-page', {}, SLOW)).toHaveTextContent(`asset ${id}`);
      expect(router.state.location.pathname).toMatch(/^\/s\/library\/assets\//);
    },
    60_000
  );

  it.each([
    ['a%2Fb', 'a/b'],
    ['a%25b', 'a%b'],
  ])(
    'a Library link with %s opens it, and a link inside Library keeps it',
    async (raw, id) => {
      renderAt(`/s/library/assets/${raw}`, VIEWER);
      expect(await screen.findByTestId('asset-page', {}, SLOW)).toHaveTextContent(`asset ${id}`);
      fireEvent.click(screen.getByRole('link', { name: 'open c1' }));
      expect(await screen.findByTestId('collection-page')).toBeInTheDocument();
    },
    60_000
  );

  it('collection and entity ids with a slash open too', async () => {
    renderAt('/s/library/collections/c%2F1', VIEWER);
    expect(await screen.findByTestId('collection-page', {}, SLOW)).toHaveTextContent(
      'collection c/1'
    );
  }, 60_000);

  it('a link into a Space the user cannot open keeps the id whole', async () => {
    const router = renderAt('/s/nope/assets/a%2Fb', VIEWER);
    expect(await screen.findByTestId('asset-page', {}, SLOW)).toHaveTextContent('asset a/b');
    expect(router.state.location.pathname).toBe('/s/library/assets/a%2Fb');
  }, 60_000);

  it('a path with a real extra slash is not an asset id', async () => {
    renderAt('/s/library/assets/a/b', VIEWER);
    expect(
      await screen.findByText('This page is not in the Library.', {}, SLOW)
    ).toBeInTheDocument();
  }, 60_000);
});

describe('the redirect', () => {
  it('replaces the entry, so Back does not bounce, and keeps the hash', async () => {
    const router = renderAt('/assets/a1?t=3#moment', VIEWER);
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/library/assets/a1'), SLOW);
    expect(router.state.location.hash).toBe('moment');
    expect(router.history.length).toBe(1);
  }, 60_000);
});

describe("Library's own controls", () => {
  it('the top-bar search stays in Library', async () => {
    const router = renderAt('/s/library/assets', VIEWER);
    const box = await screen.findByRole('searchbox', {}, SLOW);
    fireEvent.change(box, { target: { value: 'cats' } });
    fireEvent.submit(box.closest('form')!);
    await waitFor(() => expect(router.state.location.pathname).toBe('/s/library/search'));
    expect(router.state.location.search).toEqual({ q: 'cats' });
    expect(screen.queryByTestId('console-frame')).toBeNull();
  }, 60_000);

  it('mounts the Bin tools the assistant uses', async () => {
    renderAt('/s/library/search', VIEWER);
    await screen.findByTestId('search-page', {}, SLOW);
    expect(Object.keys(useFrontendToolRegistry.getState().handlers)).toEqual(
      expect.arrayContaining(['bin_add_assets', 'bin_run_pipeline'])
    );
  }, 60_000);

  it.each([
    ['/s/library/assets', 'assets-page', 'assets:read'],
    ['/s/library/collections', 'collections-page', 'collections:read'],
    ['/s/library/collections/c1', 'collection-page', 'collections:read'],
    ['/s/library/entities/e1', 'entity-page', 'entities:read'],
    ['/s/library/assets/a1', 'asset-page', 'assets:read'],
  ])(
    '%s keeps its permission gate',
    async (path, testId, scope) => {
      renderAt(
        path,
        VIEWER.filter((s) => s !== scope)
      );
      await screen.findByTestId('space-missing-scopes', {}, SLOW);
      expect(screen.queryByTestId(testId)).toBeNull();
    },
    60_000
  );
});

describe("the resolver's targets", () => {
  it.each(['console', 'library'])(
    "%s's handles round-trip through the root address",
    async (id) => {
      const m = await realRegistry.manifest(id);
      for (const kind of ['asset', 'collection', 'entity'] as const) {
        const handler = m.handles.find((h) => h.kind === kind);
        expect(handler, `${id} handles ${kind}`).toBeDefined();
        const href = resourceHref(handler!.route, 'x/1');
        if (id === 'console') {
          expect(resourceFromRootPath(href)).toEqual({ kind, id: 'x/1' });
        } else {
          expect(href.startsWith('/s/library/')).toBe(true);
        }
      }
    }
  );
});
