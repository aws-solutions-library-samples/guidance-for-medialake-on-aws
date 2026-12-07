/**
 * Data Grid — auto-load guard.
 *
 * The virtualized body calls this on every scroll frame (its rendered range
 * changes constantly), so the guard, not the caller, decides when a fetch is
 * warranted.
 */

import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useAutoLoad } from '../utils/use-auto-load';
import type { ServerPagination } from '../types';

function makeServer(overrides: Partial<ServerPagination> = {}): ServerPagination {
  return {
    hasMore: true,
    isFetchingNextPage: false,
    isLoading: false,
    isError: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    ...overrides,
  };
}

describe('useAutoLoad', () => {
  it('fetches when enabled and another page exists', () => {
    const server = makeServer();
    const { result } = renderHook(() => useAutoLoad(server, true));
    result.current();
    expect(server.fetchNextPage).toHaveBeenCalledOnce();
  });

  it('is inert when auto-loading is disabled', () => {
    const server = makeServer();
    const { result } = renderHook(() => useAutoLoad(server, false));
    result.current();
    expect(server.fetchNextPage).not.toHaveBeenCalled();
  });

  it('is inert with no more pages', () => {
    const server = makeServer({ hasMore: false });
    const { result } = renderHook(() => useAutoLoad(server, true));
    result.current();
    expect(server.fetchNextPage).not.toHaveBeenCalled();
  });

  it('is inert while a page is in flight — repeated calls do not stack requests', () => {
    const server = makeServer({ isFetchingNextPage: true });
    const { result } = renderHook(() => useAutoLoad(server, true));
    result.current();
    result.current();
    result.current();
    expect(server.fetchNextPage).not.toHaveBeenCalled();
  });

  it('is inert in an error state (auto-retrying would spin forever)', () => {
    const server = makeServer({ isError: true });
    const { result } = renderHook(() => useAutoLoad(server, true));
    result.current();
    expect(server.fetchNextPage).not.toHaveBeenCalled();
  });

  it('is inert in client mode (no server adapter)', () => {
    const { result } = renderHook(() => useAutoLoad(undefined, true));
    expect(() => result.current()).not.toThrow();
  });
});
