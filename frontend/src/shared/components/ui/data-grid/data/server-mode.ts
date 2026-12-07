/**
 * Data Grid — server-mode adapter (P2).
 *
 * Bridges a `createResourceHooks` `useInfiniteList` result (cursor pagination,
 * no total count) to the grid's `ServerAdapter` contract: flattens pages into a
 * single rows array and renames React Query's flags. The consumer hands the
 * returned adapter to `useDataGrid({ server })`.
 */

import { useMemo } from 'react';
import type { InfiniteData } from '@tanstack/react-query';
import type { CursorListPage } from '@/shared/api';
import type { ServerAdapter } from '../types';

/**
 * Structural subset of `useInfiniteList`'s return we depend on — keeps the
 * adapter decoupled from React Query's full result type while staying
 * assignable from it.
 */
export interface InfiniteListQueryLike<T> {
  /**
   * Pages fetched so far.
   *
   * Typed as `CursorListPage` rather than `ApiListResponse` because this adapter reads
   * only `data.items`: demanding the full response type also demanded a transport
   * `ResponseMeta`, which shut out every list whose meta carries domain meaning (a tiered
   * read's `searchedTier`, for one) and pushed those callers into hand-rolled paging.
   */
  data?: InfiniteData<CursorListPage<T, unknown>>;
  isLoading: boolean;
  isFetchingNextPage: boolean;
  hasNextPage: boolean;
  isError: boolean;
  /** React Query's error, forwarded so `stateRenderers.error` can report the cause. */
  error?: unknown;
  fetchNextPage: () => unknown;
  refetch: () => unknown;
}

/**
 * Optional shaping applied to the flattened pages.
 *
 * Exists because a server-mode grid often needs to DERIVE display rows — joining a name
 * lookup onto ids, formatting a projection — and without somewhere to do it inside the
 * memo, callers were forced back into client mode (`data:`) purely to run a `.map()`,
 * losing cursor paging in the process. That is the trade the invocation grids made.
 */
export interface InfiniteListAdapterOptions<T, TRow> {
  /** Must be referentially stable (wrap in `useCallback`) or the rows re-derive each render. */
  mapRows: (rows: T[]) => TRow[];
}

/**
 * One signature rather than overloads: `TRow` defaults to `T`, so a caller that passes no
 * options still gets `ServerAdapter<T>` and callers needing derived rows name both.
 */
export function useInfiniteListAdapter<T, TRow = T>(
  query: InfiniteListQueryLike<T>,
  options?: InfiniteListAdapterOptions<T, TRow>
): ServerAdapter<TRow> {
  // Keyed on `data` identity (plus the caller's stable `mapRows`). React Query's
  // structural sharing returns the PREVIOUS reference only when nothing changed and a new
  // one whenever any page content did (replaceEqualDeep rebuilds the root on any
  // difference), so this is exactly the signal the grid needs. Keying on `dataUpdatedAt`
  // as well forced a new rows array — and a full row-model rebuild plus repaint of every
  // visible cell — on every refetch that came back unchanged (each live-update
  // invalidation, each poll).
  const mapRows = options?.mapRows;
  const rows = useMemo<TRow[]>(() => {
    // Flattened inline rather than via `@/shared/api`'s helper ON PURPOSE: the data grid is
    // a reusable UI primitive and must not take a RUNTIME dependency on the app's api layer
    // (only a type one). It did briefly, and every test that mocks `@/shared/api` while
    // rendering a grid broke. `?.data?.items` is defensive because a malformed page here
    // would throw during render, outside any query error boundary.
    const flat = query.data?.pages.flatMap((page) => page?.data?.items ?? []) ?? [];
    return mapRows ? mapRows(flat as T[]) : (flat as unknown as TRow[]);
  }, [query.data, mapRows]);

  return useMemo<ServerAdapter<TRow>>(
    () => ({
      rows,
      isLoading: query.isLoading,
      isFetchingNextPage: query.isFetchingNextPage,
      hasMore: query.hasNextPage,
      isError: query.isError,
      error: query.error,
      fetchNextPage: query.fetchNextPage,
      refetch: query.refetch,
    }),
    [
      rows,
      query.isLoading,
      query.isFetchingNextPage,
      query.hasNextPage,
      query.isError,
      query.error,
      query.fetchNextPage,
      query.refetch,
    ]
  );
}
