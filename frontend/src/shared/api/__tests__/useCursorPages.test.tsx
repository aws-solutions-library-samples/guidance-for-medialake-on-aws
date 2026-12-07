/**
 * `useCursorPages` — reads every page, and says so when it stops early.
 *
 * The defect this closes is silent: a hook that returns `response.data.items`
 * shows page one and looks complete. So the assertions are about the WALK (every
 * cursor followed, in order) and about the CAP being visible rather than quiet.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';

const mockGet = vi.fn();

vi.mock('@/shared/api/apiClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../apiClient')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

import { useCursorPages } from '../useCursorPages';

interface Row {
  id: string;
}

/** A server with `pageCount` pages of one row each. */
function server(pageCount: number) {
  return (url: string) => {
    const cursor = new URL(`https://x/${url}`).searchParams.get('cursor');
    const index = cursor ? Number(cursor) : 0;
    const isLast = index >= pageCount - 1;
    return Promise.resolve({
      data: {
        items: [{ id: `row-${index}` }],
        pagination: {
          nextCursor: isLast ? null : String(index + 1),
          hasMore: !isLast,
          pageSize: 1,
        },
      },
    });
  };
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => vi.clearAllMocks());

describe('useCursorPages', () => {
  it('follows the cursor to the end instead of stopping at page one', async () => {
    mockGet.mockImplementation(server(4));
    const { result } = renderHook(
      () => useCursorPages<Row>({ queryKey: ['t', 'walk'], path: 'things' }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.rows).toHaveLength(4));
    expect(result.current.rows.map((r) => r.id)).toEqual(['row-0', 'row-1', 'row-2', 'row-3']);
    expect(result.current.hasMore).toBe(false);
    expect(result.current.truncated).toBe(false);
    expect(result.current.pageCount).toBe(4);
  });

  it('sends the cursor it was given, and only after the first page', async () => {
    mockGet.mockImplementation(server(3));
    const { result } = renderHook(
      () => useCursorPages<Row>({ queryKey: ['t', 'params'], path: 'things', pageSize: 25 }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.rows).toHaveLength(3));
    const urls = mockGet.mock.calls.map(([u]) => u as string);
    expect(urls[0]).toContain('pageSize=25');
    expect(urls[0]).not.toContain('cursor=');
    expect(urls[1]).toContain('cursor=1');
    expect(urls[2]).toContain('cursor=2');
  });

  it('stops at the cap and REPORTS it rather than implying completeness', async () => {
    mockGet.mockImplementation(server(50));
    const { result } = renderHook(
      () => useCursorPages<Row>({ queryKey: ['t', 'cap'], path: 'things', maxPages: 3 }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.truncated).toBe(true));
    expect(result.current.rows).toHaveLength(3);
    // Not "there is more you can ask for" — the cap is the reason, and it is stated.
    expect(result.current.hasMore).toBe(false);
    expect(mockGet).toHaveBeenCalledTimes(3);
  });

  it('trusts hasMore over a stray nextCursor', async () => {
    // A server that offers a cursor while saying there is nothing more must not be
    // walked: `hasMore` is the answer, the cursor is just a token.
    mockGet.mockResolvedValue({
      data: {
        items: [{ id: 'only' }],
        pagination: { nextCursor: '99', hasMore: false, pageSize: 1 },
      },
    });
    const { result } = renderHook(
      () => useCursorPages<Row>({ queryKey: ['t', 'stray'], path: 'things' }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.rows).toHaveLength(1));
    expect(mockGet).toHaveBeenCalledTimes(1);
    expect(result.current.hasMore).toBe(false);
  });

  it('fetches nothing while disabled', async () => {
    mockGet.mockImplementation(server(3));
    const { result } = renderHook(
      () => useCursorPages<Row>({ queryKey: ['t', 'off'], path: 'things', enabled: false }),
      { wrapper }
    );

    await new Promise((r) => setTimeout(r, 50));
    expect(mockGet).not.toHaveBeenCalled();
    expect(result.current.rows).toEqual([]);
  });

  it('keeps the pages it already has when a later page fails, and stops walking', async () => {
    let call = 0;
    mockGet.mockImplementation((url: string) => {
      call += 1;
      if (call >= 3) return Promise.reject(new Error('page three exploded'));
      return server(6)(url);
    });

    const { result } = renderHook(
      () => useCursorPages<Row>({ queryKey: ['t', 'partial'], path: 'things' }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.isError).toBe(true));
    // The rows already fetched survive — a mid-walk failure must not blank the list.
    expect(result.current.rows.map((r) => r.id)).toEqual(['row-0', 'row-1']);

    // And the walk STOPS. Without this the effect would re-drive fetchNextPage on
    // every render for as long as the page stayed open.
    const callsAtFailure = mockGet.mock.calls.length;
    await new Promise((r) => setTimeout(r, 200));
    expect(mockGet.mock.calls.length).toBe(callsAtFailure);
  });
});
