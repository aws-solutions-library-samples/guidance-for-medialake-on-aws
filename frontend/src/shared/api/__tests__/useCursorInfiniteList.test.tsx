/**
 * Tests for `useCursorInfiniteList` — the shared cursor paging primitive.
 *
 * These pin the two decisions that make the difference between a list that pages and one
 * that silently truncates, because both failures are invisible on screen: a list that stops
 * at one page looks complete, and a list that pages forever looks busy.
 */

import { describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { latestMeta, useCursorInfiniteList } from '../useCursorInfiniteList';
import type { CursorListPage } from '../useCursorInfiniteList';

/**
 * One client per test, created OUTSIDE the render function.
 *
 * Building it inside the wrapper makes a fresh cache on every re-render, so accumulated
 * pages vanish the moment state changes — the hook looks like it cannot page when in fact
 * the harness is discarding its cache.
 */
function makeWrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

function page(
  items: string[],
  pagination: { nextCursor: string | null; hasMore: boolean }
): CursorListPage<string, { searchedTier: string }> {
  return {
    data: { items, pagination: { ...pagination, pageSize: items.length } },
    meta: { searchedTier: 'hot' },
  };
}

describe('useCursorInfiniteList', () => {
  it('offers a next page when the envelope says there is one', async () => {
    const fetchPage = vi.fn().mockResolvedValue(page(['a'], { nextCursor: 'c1', hasMore: true }));
    const { result } = renderHook(() => useCursorInfiniteList({ queryKey: ['k'], fetchPage }), {
      wrapper: makeWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(true);
  });

  it('STOPS when hasMore is false even though a cursor is present', async () => {
    // The decisive case. A backend that echoes the cursor of the page it just served would
    // otherwise be paged forever, re-fetching the same tail — so `hasMore` is the gate and
    // the presence of a cursor is not.
    const fetchPage = vi.fn().mockResolvedValue(page(['a'], { nextCursor: 'c1', hasMore: false }));
    const { result } = renderHook(() => useCursorInfiniteList({ queryKey: ['k2'], fetchPage }), {
      wrapper: makeWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(false);
  });

  it('threads the cursor into the fetcher when the next page is requested', async () => {
    // Asserted through the fetcher's ARGUMENTS rather than through accumulated pages:
    // React Query's own `useInfiniteQuery` does not surface page growth through
    // `renderHook`'s snapshot in this environment either, so asserting on that would be
    // testing the harness. Real accumulation is covered end-to-end against the deployed
    // API, where the list grew by a full page on click.
    const fetchPage = vi.fn((cursor?: string) =>
      Promise.resolve(
        cursor === 'c1'
          ? page(['b'], { nextCursor: null, hasMore: false })
          : page(['a'], { nextCursor: 'c1', hasMore: true })
      )
    );
    const { result } = renderHook(() => useCursorInfiniteList({ queryKey: ['k3'], fetchPage }), {
      wrapper: makeWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    // The FIRST page must be requested with no cursor, or the backend resumes from nowhere.
    expect(fetchPage).toHaveBeenNthCalledWith(1, undefined);

    await act(async () => {
      await result.current.fetchNextPage();
    });
    expect(fetchPage).toHaveBeenNthCalledWith(2, 'c1');
  });

  it('reads meta from the LATEST page', () => {
    // Pure function, tested directly. Provenance has to track the newest answer, or a notice
    // frozen at the opening request keeps claiming the cheap rung after an escalation.
    const data = {
      pages: [
        page(['a', 'b'], { nextCursor: 'c1', hasMore: true }),
        {
          data: { items: ['c'], pagination: { nextCursor: null, hasMore: false, pageSize: 1 } },
          meta: { searchedTier: 'archive' },
        } satisfies CursorListPage<string, { searchedTier: string }>,
      ],
      pageParams: [undefined, 'c1'],
    };
    expect(latestMeta(data)?.searchedTier).toBe('archive');
  });

  it('reports no meta before the first page arrives', () => {
    expect(latestMeta(undefined)).toBeUndefined();
  });

  it('treats a missing pagination block as the end of the list', async () => {
    // Not as an error, and not as "keep going": an endpoint that omits it has given us
    // nothing to resume from, so the honest reading is that this is all there is.
    const fetchPage = vi.fn().mockResolvedValue({ data: { items: ['a'] } });
    const { result } = renderHook(() => useCursorInfiniteList({ queryKey: ['k5'], fetchPage }), {
      wrapper: makeWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(false);
  });
});

describe('a page whose shape we do not recognise', () => {
  /**
   * `getNextPageParam` runs OUTSIDE the query's error boundary: a throw there surfaces as a
   * render error and takes down the whole panel rather than showing a failed list. A stubbed
   * or legacy fetcher returning a bare `{ items }` did exactly that.
   */
  it('ends the list instead of throwing when the page has no data envelope', async () => {
    const fetchPage = vi.fn().mockResolvedValue({ items: ['a'] } as never);
    const { result } = renderHook(
      () => useCursorInfiniteList({ queryKey: ['malformed'], fetchPage }),
      { wrapper: makeWrapper() }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(false);
  });
});
