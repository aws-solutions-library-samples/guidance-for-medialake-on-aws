/**
 * `navigate` lands on the route the agent named, whatever form the path takes.
 *
 * The agent writes `target_path` itself, and nothing guarantees it starts with a
 * slash. TanStack Router resolves a path without one against the CURRENT
 * location, so "assets/abc" asked from the search page went to
 * `/search/assets/abc` instead of the asset.
 */
import { describe, it, expect } from 'vitest';
import { useEffect } from 'react';
import { act, render, waitFor } from '@testing-library/react';
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';

import { useApplyUiAction } from '../useApplyUiAction';

const captured: { apply: ReturnType<typeof useApplyUiAction> | null } = { apply: null };
function CaptureApply() {
  const applyAction = useApplyUiAction();
  useEffect(() => {
    captured.apply = applyAction;
  }, [applyAction]);
  return null;
}

function renderAt(start: string) {
  captured.apply = null;
  const root = createRootRoute({
    component: () => (
      <>
        <CaptureApply />
        <Outlet />
      </>
    ),
  });
  const layout = createRoute({ getParentRoute: () => root, id: '_layout' });
  const search = createRoute({ getParentRoute: () => layout, path: '/search' });
  const asset = createRoute({ getParentRoute: () => layout, path: '/assets/$assetId' });
  const router = createRouter({
    routeTree: root.addChildren([layout.addChildren([search, asset])]),
    history: createMemoryHistory({ initialEntries: [start] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

async function navigateWith(payload: Record<string, unknown>, start = '/search') {
  const router = renderAt(start);
  await waitFor(() => expect(captured.apply).not.toBeNull());
  act(() => captured.apply!({ actionId: 'a1', actionType: 'navigate', payload }));
  return router;
}

describe('useApplyUiAction — navigate', () => {
  it('goes to the asset for an absolute target_path', async () => {
    const router = await navigateWith({ target_path: '/assets/abc' });
    await waitFor(() => expect(router.state.location.pathname).toBe('/assets/abc'));
  });

  it('treats a target_path without a leading slash as an app route, not a relative one', async () => {
    const router = await navigateWith({ target_path: 'assets/abc' });
    await waitFor(() => expect(router.state.location.pathname).toBe('/assets/abc'));
  });

  it('accepts a same-origin URL and keeps its query', async () => {
    const router = await navigateWith({
      target_path: `${window.location.origin}/search?q=cats`,
    });
    await waitFor(() => expect(router.state.location.pathname).toBe('/search'));
    expect(router.state.location.search).toMatchObject({ q: 'cats' });
  });

  it('stays put for a URL on another origin', async () => {
    const router = await navigateWith({ target_path: 'https://example.com/assets/abc' });
    await new Promise((r) => setTimeout(r, 20));
    expect(router.state.location.pathname).toBe('/search');
  });

  it('still reads the legacy `path` key', async () => {
    const router = await navigateWith({ path: '/assets/xyz' });
    await waitFor(() => expect(router.state.location.pathname).toBe('/assets/xyz'));
  });
});
