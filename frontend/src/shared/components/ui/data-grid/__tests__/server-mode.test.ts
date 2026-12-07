import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { InfiniteData } from '@tanstack/react-query';
import type { ApiListResponse } from '@/shared/api';
import { useInfiniteListAdapter } from '../data/server-mode';

interface Item {
  id: string;
}

function page(
  items: Item[],
  pagination: Partial<ApiListResponse<Item>['data']['pagination']> = {}
) {
  return {
    data: {
      items,
      pagination: { nextCursor: null, hasMore: false, pageSize: 20, ...pagination },
    },
  };
}

function infinite(pages: Array<ReturnType<typeof page>>): InfiniteData<ApiListResponse<Item>> {
  return { pages, pageParams: pages.map((_, i) => (i === 0 ? undefined : `c${i}`)) };
}

const baseQuery = {
  data: undefined as InfiniteData<ApiListResponse<Item>> | undefined,
  isLoading: false,
  isFetchingNextPage: false,
  hasNextPage: false,
  isError: false,
  fetchNextPage: vi.fn(),
  refetch: vi.fn(),
};

describe('useInfiniteListAdapter', () => {
  it('flattens pages into a single rows array', () => {
    const query = {
      ...baseQuery,
      data: infinite([page([{ id: 'a' }, { id: 'b' }]), page([{ id: 'c' }])]),
    };
    const { result } = renderHook(() => useInfiniteListAdapter(query));
    expect(result.current.rows.map((r) => r.id)).toEqual(['a', 'b', 'c']);
  });

  it('returns an empty array when there is no data yet', () => {
    const { result } = renderHook(() => useInfiniteListAdapter({ ...baseQuery, isLoading: true }));
    expect(result.current.rows).toEqual([]);
    expect(result.current.isLoading).toBe(true);
  });

  it('applies mapRows to derive display rows inside the memo', () => {
    // The reason this exists: a grid that must join a name lookup onto ids had to drop to
    // client mode (and lose paging) just to run a .map(). Deriving here keeps it in server
    // mode. The map is stable across renders (wrapped by the caller in useCallback).
    const query = { ...baseQuery, data: infinite([page([{ id: 'a' }, { id: 'b' }])]) };
    const mapRows = (rows: Item[]): { label: string }[] =>
      rows.map((r) => ({ label: r.id.toUpperCase() }));
    const { result } = renderHook(() => useInfiniteListAdapter(query, { mapRows }));
    expect(result.current.rows).toEqual([{ label: 'A' }, { label: 'B' }]);
  });

  it('flattens a malformed page to no rows instead of throwing during render', () => {
    // The flatten runs during render, outside any query error boundary, so a page missing
    // its data envelope must degrade to no rows rather than crash the surface.
    const query = {
      ...baseQuery,
      data: { pages: [page([{ id: 'a' }]), undefined], pageParams: [undefined, 'c1'] } as never,
    };
    const { result } = renderHook(() => useInfiniteListAdapter<Item>(query));
    expect(result.current.rows.map((r) => r.id)).toEqual(['a']);
  });

  it('maps react-query flags onto the ServerAdapter shape', () => {
    const fetchNextPage = vi.fn();
    const refetch = vi.fn();
    const query = {
      ...baseQuery,
      data: infinite([page([{ id: 'a' }], { hasMore: true, nextCursor: 'c1' })]),
      isFetchingNextPage: true,
      hasNextPage: true,
      isError: true,
      fetchNextPage,
      refetch,
    };
    const { result } = renderHook(() => useInfiniteListAdapter(query));
    expect(result.current.hasMore).toBe(true);
    expect(result.current.isFetchingNextPage).toBe(true);
    expect(result.current.isError).toBe(true);
    result.current.fetchNextPage();
    result.current.refetch();
    expect(fetchNextPage).toHaveBeenCalledOnce();
    expect(refetch).toHaveBeenCalledOnce();
  });

  it('keeps the rows array referentially stable while data is unchanged', () => {
    const query = { ...baseQuery, data: infinite([page([{ id: 'a' }])]) };
    const { result, rerender } = renderHook(() => useInfiniteListAdapter(query));
    const first = result.current.rows;
    rerender();
    expect(result.current.rows).toBe(first);
  });
});
