/**
 * `useNodes` must return the WHOLE node catalog, not its first page.
 *
 * `GET /nodes` is cursor-paginated and defaults to 50 items. The hook used to
 * make one request and return `data.items`, so when the shipped catalog crossed
 * 50 entries everything past position 50 vanished from the entire frontend at
 * once — the palette, the canvas catalog lookup, the replay canvas and the preset
 * page all read through this hook. Nothing errored; nodes were simply absent and
 * edges rendered without their definitions.
 *
 * There was no test here, which is why the truncation could be introduced by
 * adding nodes rather than by changing code.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getMock = vi.fn();
// Only `api.get` is stubbed: `nodeKeys` is built with `createQueryKeys` from this
// same module, so replacing it wholesale breaks the hook's import graph.
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => getMock(...args) },
}));

import { useNodes } from '../nodeHooks';

function page(ids: string[], nextCursor: string | null) {
  return {
    data: {
      items: ids.map((id) => ({ nodeId: id, title: id })),
      pagination: { nextCursor, hasMore: nextCursor !== null, pageSize: ids.length },
    },
  };
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function ids(data: unknown) {
  return (data as Array<{ nodeId: string }>).map((n) => n.nodeId);
}

describe('useNodes pagination', () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it('follows the cursor and returns every node across pages', async () => {
    getMock
      .mockResolvedValueOnce(page(['a', 'b'], 'cur-1'))
      .mockResolvedValueOnce(page(['c', 'd'], 'cur-2'))
      .mockResolvedValueOnce(page(['e'], null));

    const { result } = renderHook(() => useNodes(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(ids(result.current.data)).toEqual(['a', 'b', 'c', 'd', 'e']);
    expect(getMock).toHaveBeenCalledTimes(3);
  });

  it('stops as soon as the cursor is null', async () => {
    getMock.mockResolvedValueOnce(page(['only'], null));

    const { result } = renderHook(() => useNodes(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(ids(result.current.data)).toEqual(['only']);
    expect(getMock).toHaveBeenCalledTimes(1);
  });

  it('asks for more than the server default so a small catalog costs one request', async () => {
    getMock.mockResolvedValueOnce(page(['a'], null));

    const { result } = renderHook(() => useNodes(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const url = String(getMock.mock.calls[0][0]);
    expect(url).toContain('pageSize=100');
  });

  it('carries the filters onto every page, not just the first', async () => {
    getMock.mockResolvedValueOnce(page(['a'], 'cur-1')).mockResolvedValueOnce(page(['b'], null));

    const { result } = renderHook(() => useNodes({ includeDeprecated: true }), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    for (const call of getMock.mock.calls) {
      expect(String(call[0])).toContain('include_deprecated=true');
    }
    expect(String(getMock.mock.calls[1][0])).toContain('cursor=cur-1');
  });

  it('returns a single page when the caller drives pagination itself', async () => {
    getMock.mockResolvedValueOnce(page(['a', 'b'], 'cur-9'));

    const { result } = renderHook(() => useNodes({ nextCursor: 'cur-0' }), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    // A cursor was returned, but an explicit caller asked for one page only.
    expect(ids(result.current.data)).toEqual(['a', 'b']);
    expect(getMock).toHaveBeenCalledTimes(1);
    expect(String(getMock.mock.calls[0][0])).toContain('cursor=cur-0');
  });

  it('gives up rather than spinning if the server always returns a cursor', async () => {
    // A backend bug must degrade to a partial palette, never to a hung UI.
    getMock.mockImplementation(() => Promise.resolve(page(['x'], 'always')));

    const { result } = renderHook(() => useNodes(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true), { timeout: 5000 });

    expect(getMock.mock.calls.length).toBeLessThanOrEqual(50);
    expect((result.current.data as unknown[]).length).toBeLessThanOrEqual(50);
  });
});
