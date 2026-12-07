/**
 * The users list's pagination wire contract.
 *
 * The cursor goes out as `cursor`, which is what the rest of the API reads and
 * what the shared `createResourceHooks` factory sends. This mattered enough to
 * pin: while these routes read only `nextToken`, a grid built on the standard
 * infinite hook paged nowhere — the token arrived under a name the route never
 * looked at, so page two silently re-served page one, appending duplicate rows
 * with `hasMore` stuck true. Teams had exactly that latent bug.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { createElement } from 'react';

const mockGet = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api');
  return { ...actual, api: { get: (...args: unknown[]) => mockGet(...args) } };
});

import { useUsersInfinite } from '../api/usersHooks';

function page(items: unknown[], nextCursor: string | null) {
  return {
    data: { items, pagination: { nextCursor, hasMore: nextCursor !== null, pageSize: 50 } },
  };
}

/**
 * One QueryClient per TEST, not per render.
 *
 * Built inside the wrapper component, `new QueryClient()` ran on every rerender and
 * handed the tree a fresh cache — discarding pages already fetched and any request
 * still in flight. A pagination test is exactly the case that notices: `fetchNextPage`
 * after a rerender would resolve against an empty cache.
 */
function createWrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

describe('useUsersInfinite — pagination params', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGet.mockResolvedValue(page([], null));
  });

  it('requests the first page with no cursor', async () => {
    renderHook(() => useUsersInfinite({ pageSize: 50 }), { wrapper: createWrapper() });

    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    const url = String(mockGet.mock.calls[0][0]);
    expect(url).toContain('pageSize=50');
    expect(url).not.toContain('cursor=');
    expect(url).not.toContain('nextToken=');
  });

  it('sends the next page cursor as `cursor`, not `nextToken`', async () => {
    mockGet.mockResolvedValueOnce(page([{ userId: 'u1' }], 'tok-page-2'));

    const { result } = renderHook(() => useUsersInfinite({ pageSize: 50 }), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.hasNextPage).toBe(true));

    mockGet.mockResolvedValueOnce(page([{ userId: 'u2' }], null));
    await result.current.fetchNextPage();

    const url = String(mockGet.mock.calls[1][0]);
    expect(url).toContain('cursor=tok-page-2');
    expect(url).not.toContain('nextToken=');
  });

  it('passes q and status through, dropping the ALL sentinel', async () => {
    renderHook(() => useUsersInfinite({ pageSize: 50, q: ' alice ', status: 'ALL' }), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    const url = String(mockGet.mock.calls[0][0]);
    expect(url).toContain('q=alice'); // trimmed
    expect(url).not.toContain('status=');
  });
});
