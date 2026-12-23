/**
 * The asset page inside Library, with the real page logic (`AssetDetailRoutePage`) and Library's
 * own wrapper (`LibraryAssetPage`, `usePageNavigate`). Only the page body (`AssetDetailPage`)
 * is a stub that hands its callbacks to the test. Covers:
 *
 * - the "Search Results" crumb returns to the search the reader came from, query and filters
 *   kept, after a reload too (the search is stored in session storage);
 * - the page's own navigate keeps `replace` and the history state;
 * - the "being left" check (`isThisPage`): a write is dropped while another asset is loading,
 *   and made while the same asset is;
 * - the same check on Console's own route (no `isThisPage` given).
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
  Outlet,
} from '@tanstack/react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AbilityContext, createAbilityFor } from '@/authorization';
import { SpaceContext } from '../context';
import { PathMapProvider } from '@/shared/components/navigation/spaceLinks';
import { LIBRARY_PATHS } from '../../../../../extensions/spaces/library/1.0.0/src/paths';

type PageProps = {
  assetId: string;
  tabSearchConsumed: boolean;
  onBreadcrumbNavigate: (href: string) => void;
  onNavigateToAsset: (id: string) => void;
  onTabSearchChange: (
    patch: { leftTab?: string },
    options?: { replace?: boolean; consumed?: boolean }
  ) => void;
};

vi.mock('@/features/asset-detail', () => ({
  AssetDetailPage: (p: PageProps) => (
    <div data-testid="detail">
      asset {p.assetId}
      <button type="button" onClick={() => p.onBreadcrumbNavigate('/search')}>
        crumb search
      </button>
      <button type="button" onClick={() => p.onBreadcrumbNavigate('/assets')}>
        crumb assets
      </button>
      <button type="button" onClick={() => p.onNavigateToAsset('a2')}>
        next asset
      </button>
      <button type="button" onClick={() => p.onTabSearchChange({ leftTab: 'files' })}>
        write tab
      </button>
      <button
        type="button"
        onClick={() => p.onTabSearchChange({ leftTab: 'files' }, { replace: true, consumed: true })}
      >
        write tab quietly
      </button>
    </div>
  ),
  AssetDetailError: () => null,
  useAssetDetailActions: () => ({
    setNavigationContext: vi.fn(),
    setDeepLinkSegment: vi.fn(),
    setFocus: vi.fn(),
    setActiveLeftTab: vi.fn(),
    setActiveRightTab: vi.fn(),
  }),
}));
vi.mock('@/features/me/api/meHooks', () => ({ useRecordAssetTouch: () => ({ mutate: vi.fn() }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { AssetDetailRoutePage } from '@/features/asset-detail/pages/AssetDetailRoutePage';
import { LibraryAssetPage } from '@/spaces/library/src/pages';
import { getLastSearchHref, setLastSearchHref } from '@/features/search/lastSearchHref';

const ability = createAbilityFor({
  userId: 'u',
  tenantId: 't',
  email: 'u@example.com',
  scopes: ['assets:read', 'search:read'],
} as never);

/** A route whose destination takes a while to load, so a navigation to it stays pending. */
const slow = { release: null as null | (() => void), armed: false };
const holdDestination = (to: string) =>
  new Promise<void>((resolve) => {
    slow.release = resolve;
    void to;
  });

function Where() {
  const l = useLocation();
  return (
    <output data-testid="where">
      {l.pathname}
      {JSON.stringify(l.search)}
      {JSON.stringify(l.state)}
    </output>
  );
}

function renderLibrary(path: string, hold?: string) {
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={new QueryClient()}>
        <AbilityContext.Provider value={ability}>
          <PathMapProvider map={LIBRARY_PATHS}>
            <SpaceContext.Provider
              value={
                {
                  id: 'library',
                  subpath: '',
                  missingScopes: [],
                  navigate: () => {},
                } as never
              }
            >
              <Where />
              <Page />
            </SpaceContext.Provider>
          </PathMapProvider>
        </AbilityContext.Provider>
      </QueryClientProvider>
    ),
  });
  // The app's layout route sits between the root and the Space route, so the route id is
  // `/_layout/s/$spaceId/$`, the one Library's pages name.
  const layout = createRoute({ getParentRoute: () => root, id: '_layout', component: Outlet });
  const space = createRoute({
    getParentRoute: () => layout,
    path: '/s/$spaceId/$',
    loaderDeps: ({ search }) => search,
    loader: ({ location }) =>
      hold && slow.armed && location.pathname === hold ? holdDestination(hold) : undefined,
    component: () => null,
  });
  function Page() {
    const { _splat } = space.useParams() as { _splat?: string };
    const id = decodeURIComponent((_splat ?? '').replace(/^assets\//, ''));
    return <LibraryAssetPage assetId={id} />;
  }
  const history = createMemoryHistory({ initialEntries: [path] });
  const router = createRouter({
    routeTree: root.addChildren([layout.addChildren([space])]),
    history,
  });
  render(<RouterProvider router={router} />);
  return { router, history };
}

function renderConsole(path: string, hold: string) {
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={new QueryClient()}>
        <AbilityContext.Provider value={ability}>
          <Where />
          <Page />
        </AbilityContext.Provider>
      </QueryClientProvider>
    ),
  });
  const asset = createRoute({
    getParentRoute: () => root,
    path: '/assets/$assetId',
    loader: ({ location }) =>
      slow.armed && location.pathname === hold ? holdDestination(hold) : undefined,
    component: () => null,
  });
  function Page() {
    const { assetId } = asset.useParams();
    const navigate = asset.useNavigate();
    return (
      <AssetDetailRoutePage
        assetId={assetId}
        search={{}}
        navigate={navigate as never}
        routeId={asset.id}
      />
    );
  }
  const router = createRouter({
    routeTree: root.addChildren([asset]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  sessionStorage.clear();
  slow.release = null;
  slow.armed = false;
});

const where = () => screen.getByTestId('where').textContent ?? '';

describe('the "Search Results" crumb in Library', () => {
  it('goes back to the search the reader came from, query and filters kept', async () => {
    setLastSearchHref('/search?q=cats&f=%7B%22type%22%3A%5B%22video%22%5D%7D');
    renderLibrary('/s/library/assets/a1');
    fireEvent.click(await screen.findByRole('button', { name: 'crumb search' }));
    await waitFor(() => expect(where()).toContain('/s/library/search'));
    expect(where()).toContain('"q":"cats"');
    expect(where()).toContain('"f"');
  });

  it('works after a reload: only session storage remembers the search', async () => {
    setLastSearchHref('/search?q=dogs');
    expect(getLastSearchHref()).toBe('/search?q=dogs');
    renderLibrary('/s/library/assets/a9');
    fireEvent.click(await screen.findByRole('button', { name: 'crumb search' }));
    await waitFor(() => expect(where()).toContain('"q":"dogs"'));
  });

  it('with nothing remembered it goes to Library search, never Console', async () => {
    renderLibrary('/s/library/assets/a1');
    fireEvent.click(await screen.findByRole('button', { name: 'crumb search' }));
    await waitFor(() => expect(where()).toContain('/s/library/search'));
  });

  it('the assets crumb goes to the Library list', async () => {
    renderLibrary('/s/library/assets/a1');
    fireEvent.click(await screen.findByRole('button', { name: 'crumb assets' }));
    await waitFor(() => expect(where().startsWith('/s/library/assets{')).toBe(true));
  });

  it('the next-asset button stays in Library', async () => {
    renderLibrary('/s/library/assets/a1');
    fireEvent.click(await screen.findByRole('button', { name: 'next asset' }));
    await waitFor(() => expect(where()).toContain('/s/library/assets/a2'));
  });
});

describe("the page's own navigate in Library", () => {
  it('writes the tab into the search of the Library address', async () => {
    renderLibrary('/s/library/assets/a1');
    fireEvent.click(await screen.findByRole('button', { name: 'write tab' }));
    await waitFor(() => expect(where()).toContain('"leftTab":"files"'));
    expect(where()).toContain('/s/library/assets/a1');
  });

  it('keeps `replace` and the history state', async () => {
    const { history } = renderLibrary('/s/library/assets/a1');
    const before = history.length;
    fireEvent.click(await screen.findByRole('button', { name: 'write tab quietly' }));
    await waitFor(() => expect(where()).toContain('"assetDetailTabsConsumed":true'));
    expect(history.length).toBe(before);
  });

  it('a write without `replace` adds an entry', async () => {
    const { history } = renderLibrary('/s/library/assets/a1');
    const before = history.length;
    fireEvent.click(await screen.findByRole('button', { name: 'write tab' }));
    await waitFor(() => expect(where()).toContain('"leftTab"'));
    expect(history.length).toBe(before + 1);
  });
});

describe('being left (isThisPage)', () => {
  it('Library: a write while another asset loads is dropped', async () => {
    renderLibrary('/s/library/assets/a1', '/s/library/assets/a2');
    const next = await screen.findByRole('button', { name: 'next asset' });
    slow.armed = true;
    fireEvent.click(next);
    await waitFor(() => expect(where()).toContain('/s/library/assets/a2'));
    fireEvent.click(screen.getByRole('button', { name: 'write tab' }));
    expect(where()).not.toContain('leftTab');
    await act(async () => slow.release?.());
  });

  it('Library: a write while the same asset reloads is made', async () => {
    renderLibrary('/s/library/assets/a1', '/s/library/assets/a1');
    const first = await screen.findByRole('button', { name: 'write tab' });
    slow.armed = true;
    fireEvent.click(first); // starts a navigation to the same asset that stays pending
    await waitFor(() => expect(where()).toContain('"leftTab":"files"'));
    fireEvent.click(screen.getByRole('button', { name: 'write tab quietly' }));
    await waitFor(() => expect(where()).toContain('"assetDetailTabsConsumed":true'));
    await act(async () => slow.release?.());
  });

  it("Console's own route: a write while another asset loads is dropped", async () => {
    const router = renderConsole('/assets/a1', '/assets/a2');
    const next = await screen.findByRole('button', { name: 'next asset' });
    slow.armed = true;
    fireEvent.click(next);
    await waitFor(() => expect(router.state.location.pathname).toBe('/assets/a2'));
    fireEvent.click(screen.getByRole('button', { name: 'write tab' }));
    expect(where()).not.toContain('leftTab');
    await act(async () => slow.release?.());
  });
});
