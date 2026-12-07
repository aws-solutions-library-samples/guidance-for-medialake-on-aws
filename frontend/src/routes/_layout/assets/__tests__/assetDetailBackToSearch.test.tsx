/**
 * Browser Back from an asset opened from search must land on the search results.
 *
 * A real router with memory history and the REAL tab-search sync hook, because the
 * defect lives in the history entries the asset page writes on arrival.
 */
import { useEffect, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRouteWithContext,
  createRoute,
  createRouter,
  useLocation,
} from '@tanstack/react-router';

vi.mock('@/features/asset-detail', async () => {
  const { useAssetDetailTabSearchSync } =
    await import('@/features/asset-detail/hooks/useAssetDetailTabSearchSync');
  const { useAssetDetailActions, useNavigationContext } =
    await import('@/features/asset-detail/store/assetDetailStore');
  return {
    AssetDetailPage: (props: {
      assetId: string;
      leftTab?: never;
      rightTab?: never;
      hasRepresentationFocus: boolean;
      tabSearchConsumed?: boolean;
      onTabSearchChange?: never;
      onBack?: () => void;
      onBreadcrumbNavigate?: (href: string) => void;
    }) => {
      useAssetDetailTabSearchSync({
        assetId: props.assetId,
        assetType: 'video',
        leftTab: props.leftTab,
        rightTab: props.rightTab,
        hasRepresentationFocus: props.hasRepresentationFocus,
        searchConsumed: props.tabSearchConsumed,
        setActivePanel: () => {},
        onSearchChange: props.onTabSearchChange,
      });
      const navigationContext = useNavigationContext();
      return (
        <div data-testid="asset-page">
          <span data-testid="nav-source">{navigationContext?.source ?? 'none'}</span>
          {props.assetId}
          <button type="button" onClick={props.onBack}>
            in-page back
          </button>
          <button type="button" onClick={() => props.onBreadcrumbNavigate?.('/search')}>
            search crumb
          </button>
        </div>
      );
    },
    AssetDetailError: ({ error }: { error: Error }) => <div>{error.message}</div>,
    useAssetDetailActions,
  };
});
vi.mock('@/features/asset-detail/api/queries', () => ({
  fetchAsset: async (assetId: string) => ({ assetId, name: 'clip', type: 'video' }),
}));
vi.mock('@/features/me/api/meHooks', () => ({
  useRecordAssetTouch: () => ({ mutate: vi.fn() }),
}));

import { Route as AssetDetailRoute } from '../$assetId';
import { setLastSearchHref } from '@/features/search/lastSearchHref';

// Records its address the way the real search page does.
function SearchStub() {
  const href = useLocation({ select: (location) => location.href });
  useEffect(() => setLastSearchHref(href), [href]);
  return <div data-testid="search-page" />;
}

const ASSET_ID = 'asset-1';

function buildRouter(initialHref = '/search?q=sunset') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRouteWithContext<{ queryClient: QueryClient }>()({
    component: () => <Outlet />,
  });
  const layoutRoute = createRoute({ getParentRoute: () => rootRoute, id: '_layout' });
  const searchRoute = createRoute({
    getParentRoute: () => layoutRoute,
    path: '/search',
    validateSearch: (s: Record<string, unknown>) => ({ q: s.q as string | undefined }),
    component: SearchStub,
  });
  const assetsRoute = createRoute({ getParentRoute: () => layoutRoute, path: '/assets' });
  const assetsIndexRoute = createRoute({
    getParentRoute: () => assetsRoute,
    path: '/',
    component: () => <div data-testid="assets-page" />,
  });
  const assetDetailRoute = AssetDetailRoute.update({
    id: '/$assetId',
    path: '/$assetId',
    getParentRoute: () => assetsRoute,
  } as never);
  const routeTree = rootRoute.addChildren([
    layoutRoute.addChildren([
      searchRoute,
      assetsRoute.addChildren([assetsIndexRoute, assetDetailRoute]),
    ]),
  ]);
  const router = createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: [initialHref] }),
    defaultPendingMinMs: 0,
  });
  return { router, queryClient };
}

function Harness({ children, queryClient }: { children: ReactNode; queryClient: QueryClient }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

afterEach(() => {
  cleanup();
  sessionStorage.clear();
});

describe.each([
  ['grid card (no search params)', {}],
  ['moment row (source=search, t)', { source: 'search', t: 12 }],
  [
    'segment row (seg + lane)',
    { source: 'search', t: 12.5, te: 18.25, seg: 't:12.5-18.25', lane: 'transcript' },
  ],
])('asset opened from search via %s', (_label, search) => {
  it('browser Back returns to the search results', async () => {
    const { router, queryClient } = buildRouter();
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    await screen.findByTestId('search-page');

    await act(async () => {
      await router.navigate({
        to: '/assets/$assetId',
        params: { assetId: ASSET_ID },
        search: search as never,
      });
    });
    await screen.findByTestId('asset-page');
    await waitFor(() =>
      expect(router.state.location.state).toMatchObject({ assetDetailTabsConsumed: true })
    );
    // Let any further effects settle.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    const entriesOnAsset = router.history.length;

    await act(async () => {
      router.history.back();
      await new Promise((r) => setTimeout(r, 50));
    });

    expect({ entriesOnAsset, path: router.state.location.pathname }).toEqual({
      entriesOnAsset: 2,
      path: '/search',
    });
    expect(router.state.location.search).toMatchObject({ q: 'sunset' });
  });
});

describe('asset page in-page back arrow', () => {
  it('returns to the search it was opened from', async () => {
    const { router, queryClient } = buildRouter();
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    await screen.findByTestId('search-page');
    await act(async () => {
      await router.navigate({ to: '/assets/$assetId', params: { assetId: ASSET_ID } });
    });
    fireEvent.click(await screen.findByText('in-page back'));
    await screen.findByTestId('search-page');
    expect(router.state.location.search).toMatchObject({ q: 'sunset' });
  });

  it('falls back to the asset list on a cold open', async () => {
    const { router, queryClient } = buildRouter(`/assets/${ASSET_ID}`);
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    fireEvent.click(await screen.findByText('in-page back'));
    await screen.findByTestId('assets-page');
    expect(router.state.location.pathname).toBe('/assets');
  });
});

describe('asset page "Search Results" crumb', () => {
  it('opens the search the reader came from, not an empty one', async () => {
    const { router, queryClient } = buildRouter('/search?q=sunset');
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    await screen.findByTestId('search-page');
    await act(async () => {
      await router.navigate({
        to: '/assets/$assetId',
        params: { assetId: ASSET_ID },
        search: { source: 'search' } as never,
      });
    });
    fireEvent.click(await screen.findByText('search crumb'));
    await screen.findByTestId('search-page');
    expect(router.state.location.search).toMatchObject({ q: 'sunset' });
  });

  it('falls back to /search when no search was seen', async () => {
    const { router, queryClient } = buildRouter(`/assets/${ASSET_ID}`);
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    fireEvent.click(await screen.findByText('search crumb'));
    await screen.findByTestId('search-page');
    expect(router.state.location.pathname).toBe('/search');
  });
});

describe('asset page navigation context', () => {
  const contextSource = () => screen.getByTestId('nav-source').textContent;

  it("does not inherit the previous visit's origin", async () => {
    const { router, queryClient } = buildRouter('/search?q=sunset');
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    await screen.findByTestId('search-page');
    await act(async () => {
      await router.navigate({
        to: '/assets/$assetId',
        params: { assetId: ASSET_ID },
        search: { source: 'search' } as never,
      });
    });
    await waitFor(() => expect(contextSource()).toBe('search'));

    // The next asset is opened from somewhere that names no origin (the asset list).
    await act(async () => {
      await router.navigate({ to: '/assets/$assetId', params: { assetId: 'asset-2' } });
    });
    await waitFor(() => expect(contextSource()).toBe('none'));
  });
});
