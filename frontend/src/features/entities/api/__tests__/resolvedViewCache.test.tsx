/**
 * Resolved-view caching + prefetch (perf: no "Loading" shell on every open).
 *
 * The resolved definition is keyed by entity TYPE, so it is fetched once and
 * reused. Two behaviours are pinned here because they are what removes the
 * neutral shell on navigation:
 *
 * 1. `useResolvedView` has a non-zero `staleTime`, so a second mount for the
 *    same type serves from cache and issues NO second request.
 * 2. `usePrefetchResolvedViews` warms the exact cache entry the renderer reads —
 *    deferred to idle, so it never competes with the list's own first paint —
 *    so the first entity open of a prefetched type is already a cache hit.
 *
 * Only the HTTP layer is stubbed; the QueryClient and hooks are real.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';

const mockGet = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

import { useResolvedView, usePrefetchResolvedViews, resolvedViewKey } from '../index';

const RESOLVED = {
  entityType: 'person',
  scope: 'platform',
  version: 1,
  rung: 'platform',
  body: { arrangement: 'rail', schemaVersion: '1', sections: [] },
};

function makeClient() {
  // No global staleTime override — the hook's own staleTime must do the work.
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function wrapper(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockResolvedValue({ data: RESOLVED });
});

/**
 * Install a controllable `requestIdleCallback`, since jsdom has none.
 *
 * The prefetch defers itself off the first-paint critical path, so a test that merely
 * `waitFor`s is racing a timer (and loses: the no-idle fallback is a 1s `setTimeout` and
 * `waitFor` gives up at 1s). Driving idle explicitly makes the deferral observable
 * instead — which is the behaviour worth pinning, not an implementation detail.
 */
function installIdleCallback() {
  const pending: Array<() => void> = [];
  vi.stubGlobal('requestIdleCallback', (cb: () => void) => {
    pending.push(cb);
    return pending.length;
  });
  vi.stubGlobal('cancelIdleCallback', () => {});
  return {
    /** Run everything queued for idle, as the browser would once it is free. */
    flush: () => {
      const queued = pending.splice(0, pending.length);
      for (const cb of queued) cb();
    },
    pendingCount: () => pending.length,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('useResolvedView caching', () => {
  it('fetches once for a type and serves the second mount from cache (no shell refetch)', async () => {
    const client = makeClient();
    const { result, unmount } = renderHook(() => useResolvedView('person'), {
      wrapper: wrapper(client),
    });
    await waitFor(() => expect(result.current.data).toEqual(RESOLVED));
    expect(mockGet).toHaveBeenCalledTimes(1);
    unmount();

    // Re-open the same type: cache is fresh (staleTime), so data is immediate
    // and no second request is issued — this is the removed "Loading" shell.
    const second = renderHook(() => useResolvedView('person'), { wrapper: wrapper(client) });
    expect(second.result.current.data).toEqual(RESOLVED);
    expect(mockGet).toHaveBeenCalledTimes(1);
  });

  it('does not fetch until an entity type is known (empty disables the query)', () => {
    const client = makeClient();
    renderHook(() => useResolvedView(''), { wrapper: wrapper(client) });
    expect(mockGet).not.toHaveBeenCalled();
  });
});

describe('usePrefetchResolvedViews', () => {
  it('warms the exact cache entry the renderer reads, one request per type', async () => {
    const idle = installIdleCallback();
    const client = makeClient();
    renderHook(() => usePrefetchResolvedViews(['person', 'location']), {
      wrapper: wrapper(client),
    });

    // Deferred, not skipped: nothing is in flight until the browser is idle. This is the
    // whole point of the wrapper — on a cold list open this used to fire one request per
    // catalog type at the exact moment the entity page, the catalog and every card
    // thumbnail were also competing for the connection pool.
    expect(mockGet).not.toHaveBeenCalled();

    idle.flush();

    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
    expect(mockGet).toHaveBeenCalledWith('entity-views/resolve?entityType=person');
    expect(mockGet).toHaveBeenCalledWith('entity-views/resolve?entityType=location');

    // The primed entry is the one useResolvedView reads → an immediate cache hit.
    expect(client.getQueryData(resolvedViewKey('person', null))).toEqual(RESOLVED);
    const view = renderHook(() => useResolvedView('person'), { wrapper: wrapper(client) });
    expect(view.result.current.data).toEqual(RESOLVED);
  });

  it('cancels the idle work when the list unmounts before it runs', () => {
    // Navigating away from the list must not pay for speculation about a click that is now
    // impossible.
    const cancel = vi.fn();
    const pending: Array<() => void> = [];
    vi.stubGlobal('requestIdleCallback', (cb: () => void) => {
      pending.push(cb);
      return 42;
    });
    vi.stubGlobal('cancelIdleCallback', cancel);

    const client = makeClient();
    const { unmount } = renderHook(() => usePrefetchResolvedViews(['person']), {
      wrapper: wrapper(client),
    });
    unmount();

    expect(cancel).toHaveBeenCalledWith(42);
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('dedupes and ignores empty ids, and does not storm on re-render', async () => {
    const idle = installIdleCallback();
    const client = makeClient();
    const { rerender } = renderHook(({ ids }) => usePrefetchResolvedViews(ids), {
      wrapper: wrapper(client),
      initialProps: { ids: ['person', 'person', ''] },
    });
    idle.flush();
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(1));
    // Same set on re-render → prefetchQuery no-ops on the fresh entry.
    rerender({ ids: ['person'] });
    idle.flush();
    expect(mockGet).toHaveBeenCalledTimes(1);
  });
});
