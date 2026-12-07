/**
 * Data Grid — auto-load guard for cursor pagination.
 *
 * Shared by both bodies so "fetch the next page" has ONE set of preconditions:
 * auto-loading is on, another page exists, one is not already in flight, and the
 * query is not in an error state (auto-retrying a failed page would spin
 * forever — the footer offers an explicit retry instead).
 */

import { useCallback } from 'react';
import type { ServerPagination } from '../types';

/**
 * Returns a guarded `fetchNextPage` that is safe to call on every scroll frame:
 * it no-ops unless a fetch is actually warranted.
 */
export function useAutoLoad(server: ServerPagination | undefined, enabled: boolean): () => void {
  const hasMore = server?.hasMore ?? false;
  const isFetchingNextPage = server?.isFetchingNextPage ?? false;
  const isError = server?.isError ?? false;
  const fetchNextPage = server?.fetchNextPage;

  return useCallback(() => {
    if (!enabled || !hasMore || isFetchingNextPage || isError) return;
    fetchNextPage?.();
  }, [enabled, hasMore, isFetchingNextPage, isError, fetchNextPage]);
}
