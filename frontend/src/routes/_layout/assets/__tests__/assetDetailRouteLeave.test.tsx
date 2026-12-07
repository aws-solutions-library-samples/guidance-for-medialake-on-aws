/**
 * Asset detail route — leaving it must not rewrite where the user is going.
 *
 * Live report: "view on canvas", any sidebar link and Back from an asset page all
 * landed on `/assets/undefined?executionId=…&live=false` ("Asset unavailable").
 * The router moves `state.location` to the destination the moment a navigation
 * starts while this route keeps rendering until the destination has loaded; in that
 * window the location's `assetDetailTabsConsumed` flag read as "not consumed", the
 * tab-search sync re-fired, and its `from`-relative `replace` was interpolated with
 * the DESTINATION's params — no `$assetId` — over the destination's own search.
 *
 * A real router with memory history, because the defect lives in the interplay of
 * router state and this component's effects; a mocked `navigate` cannot see it. The
 * page body is a stub that reacts to the consumed flag exactly the way
 * `useAssetDetailTabSearchSync` does (write once, `replace`, mark consumed).
 */
import { useEffect, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRouteWithContext,
  createRoute,
  createRouter,
} from '@tanstack/react-router';

const m = vi.hoisted(() => ({
  // How many times the stub page asked the route to write its tab search.
  tabWrites: [] as Array<{ patch: unknown; options: unknown }>,
}));

vi.mock('@/features/asset-detail', () => ({
  AssetDetailPage: ({
    assetId,
    tabSearchConsumed,
    onTabSearchChange,
  }: {
    assetId: string;
    tabSearchConsumed?: boolean;
    onTabSearchChange?: (patch: unknown, options?: unknown) => void;
  }) => {
    // Mirrors the sync hook's consumption write: an entry that still carries an
    // explicit tab intent and is not yet marked consumed gets marked, in place.
    useEffect(() => {
      if (!tabSearchConsumed && onTabSearchChange) {
        const call = { patch: {}, options: { replace: true, consumed: true } };
        m.tabWrites.push(call);
        onTabSearchChange(call.patch, call.options);
      }
    }, [tabSearchConsumed, onTabSearchChange]);
    return <div data-testid="asset-page">{assetId}</div>;
  },
  AssetDetailError: ({ error }: { error: Error }) => (
    <div data-testid="asset-error">{error.message}</div>
  ),
  useAssetDetailActions: () => ({
    setNavigationContext: vi.fn(),
    setFocus: vi.fn(),
    setActiveLeftTab: vi.fn(),
    setActiveRightTab: vi.fn(),
    setDeepLinkSegment: vi.fn(),
  }),
}));
vi.mock('@/features/asset-detail/api/queries', () => ({
  fetchAsset: async (assetId: string) => ({ assetId, name: 'clip', type: 'video' }),
}));
vi.mock('@/features/me/api/meHooks', () => ({
  useRecordAssetTouch: () => ({ mutate: vi.fn() }),
}));

import { Route as AssetDetailRoute } from '../$assetId';

const ASSET_ID = '01a14710d08d_664621bc4863';

function buildRouter(initialHref: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const rootRoute = createRootRouteWithContext<{ queryClient: QueryClient }>()({
    component: () => <Outlet />,
  });
  const layoutRoute = createRoute({ getParentRoute: () => rootRoute, id: '_layout' });
  const assetsRoute = createRoute({ getParentRoute: () => layoutRoute, path: '/assets' });
  const assetDetailRoute = AssetDetailRoute.update({
    id: '/$assetId',
    path: '/$assetId',
    getParentRoute: () => assetsRoute,
  } as never);

  // A destination whose loader we hold open, so the departure stays in flight long
  // enough for the asset route to re-render against the moved location — the exact
  // window the defect lived in. Its search is the shape from the live report.
  let releaseCanvas!: () => void;
  const canvasGate = new Promise<void>((resolve) => {
    releaseCanvas = resolve;
  });
  const canvasRoute = createRoute({
    getParentRoute: () => layoutRoute,
    path: '/workflows/canvas/$pipelineId',
    validateSearch: (search: Record<string, unknown>) => ({
      executionId: String(search.executionId ?? ''),
      live: search.live === true || search.live === 'true',
    }),
    loader: () => canvasGate,
    component: () => <div data-testid="canvas-page" />,
  });

  const routeTree = rootRoute.addChildren([
    layoutRoute.addChildren([assetsRoute.addChildren([assetDetailRoute]), canvasRoute]),
  ]);
  const router = createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: [initialHref] }),
    defaultPendingMinMs: 0,
  });
  return { router, queryClient, releaseCanvas };
}

function Harness({ children, queryClient }: { children: ReactNode; queryClient: QueryClient }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

afterEach(() => {
  cleanup();
  m.tabWrites.length = 0;
});

describe('asset detail route — departure', () => {
  it('marks a fresh tab link consumed in place, once', async () => {
    const { router, queryClient } = buildRouter(
      `/assets/${ASSET_ID}?leftTab=files&rightTab=asset-metadata`
    );
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    await screen.findByTestId('asset-page');
    await waitFor(() =>
      expect(router.state.location.state).toMatchObject({ assetDetailTabsConsumed: true })
    );
    expect(m.tabWrites).toHaveLength(1);
    // `replace`: the entry is rewritten, not stacked.
    expect(router.history.length).toBe(1);
    expect(router.state.location.pathname).toBe(`/assets/${ASSET_ID}`);
  });

  it('keeps the destination intact when the user leaves mid-sync (view on canvas)', async () => {
    const { router, queryClient, releaseCanvas } = buildRouter(
      `/assets/${ASSET_ID}?leftTab=files&rightTab=asset-metadata`
    );
    render(
      <Harness queryClient={queryClient}>
        <RouterProvider router={router} />
      </Harness>
    );
    await screen.findByTestId('asset-page');
    await waitFor(() =>
      expect(router.state.location.state).toMatchObject({ assetDetailTabsConsumed: true })
    );

    // The ExecutionDetail header link, verbatim: destination with its own search
    // and no `assetId` anywhere in its params. Not awaited — it resolves only when
    // the gated loader does.
    let departure!: Promise<void>;
    await act(async () => {
      departure = router.navigate({
        to: '/workflows/canvas/$pipelineId',
        params: { pipelineId: 'pipe-1' },
        search: { executionId: 'exec-1', live: false },
      });
      await Promise.resolve();
    });
    // Departure in flight: the location has moved, the asset page still renders.
    expect(router.state.location.pathname).toBe('/workflows/canvas/pipe-1');
    expect(screen.getByTestId('asset-page')).toBeInTheDocument();

    await act(async () => {
      releaseCanvas();
      await departure;
    });
    await screen.findByTestId('canvas-page');

    // The defect replaced this with `/assets/undefined?executionId=exec-1&live=false`.
    expect(router.state.location.pathname).toBe('/workflows/canvas/pipe-1');
    expect(router.state.location.search).toEqual({ executionId: 'exec-1', live: false });
    // The only tab write was the one that consumed the asset entry on arrival.
    expect(m.tabWrites).toHaveLength(1);
  });
});
