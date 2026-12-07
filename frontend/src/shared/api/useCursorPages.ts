/**
 * `useCursorPages` — read a cursor-paginated list endpoint to the END, once.
 *
 * ## The bug class this exists to close
 *
 * Every list endpoint in this API answers with the same envelope —
 * `{ items, pagination: { nextCursor, hasMore, pageSize } }` — and the backend's
 * `encode_cursor` / `decode_cursor` are shared utilities, so the wire contract is
 * consistent. The frontend is where it leaks: a dozen-plus hooks are written as
 *
 * ```ts
 * queryFn: async () => (await api.get<ApiListResponse<T>>(path)).data.items
 * ```
 *
 * which silently discards `pagination` and shows the FIRST PAGE ONLY. Nothing
 * errors, nothing warns; a list just quietly stops at 20 or 50 rows, and the
 * screen looks complete. `features/entities/api`'s relationships read was one of
 * these.
 *
 * ## Why this is not "just use the factories"
 *
 * `createResourceHooks` and `createNestedResourceHooks` already do cursors
 * correctly (`getNextPageParam` off `pagination.nextCursor`), and a hook that fits
 * a factory should use one. But both constrain `TEntity extends BaseEntity` — an
 * `id`-bearing record with CRUD and optimistic-update machinery attached. Plenty
 * of list payloads are not that shape: a relationship EDGE is keyed by
 * `relationshipId`, a section row is a projection with no identity of its own.
 * Those hooks currently hand-roll a `useQuery` and truncate. This is the shared
 * primitive they can adopt instead, so "read every page" stops being something
 * each caller has to remember.
 *
 * ## Bounded on purpose
 *
 * `maxPages` caps the walk. An unbounded loop over a list that grows without
 * limit is a page that gets slower forever, and this hook's whole job is to be
 * usable by a screen that renders everything it fetched. When the cap is hit the
 * result says so through `truncated`, so the caller can tell the reader that what
 * they see is not all of it — the one thing a silently-truncating list never did.
 *
 * @example
 * const { rows, truncated } = useCursorPages<RelationshipRow>({
 *   queryKey: ['entities', entityId, 'relationships', 'all'],
 *   path: `entities/${entityId}/relationships`,
 *   enabled: entityId !== '',
 * });
 */

import { useEffect } from 'react';
import { useInfiniteQuery, type InfiniteData } from '@tanstack/react-query';
import { api } from './apiClient';
import type { ApiListResponse } from './types';

/** Pages fetched before the walk stops and reports `truncated`. */
export const DEFAULT_MAX_CURSOR_PAGES = 20;

export interface UseCursorPagesOptions {
  /** Cache identity. Must carry everything that changes the response. */
  queryKey: readonly unknown[];
  /** Path WITHOUT paging params — they are appended here. */
  path: string;
  /** Rows per request. The server may cap this lower; its answer wins. */
  pageSize?: number;
  /** Held reads never fetch (and never sit falsely at "loading"). */
  enabled?: boolean;
  /** Safety ceiling on the walk. See the module doc. */
  maxPages?: number;
  staleTime?: number;
  /** Extra query params, applied to every page request. */
  params?: Record<string, string>;
}

export interface CursorPagesResult<TRow> {
  /** Every row fetched so far, flattened in server order. */
  rows: TRow[];
  /** First load, nothing to show yet. */
  isLoading: boolean;
  /** A later page is in flight — the list is usable meanwhile. */
  isFetchingNextPage: boolean;
  isError: boolean;
  /** The server says there is more AND the cap has not been reached. */
  hasMore: boolean;
  /**
   * The cap stopped the walk while the server still had more. The caller MUST
   * surface this: a capped list that claims to be complete is the defect this
   * hook was written to remove, only with a different number.
   */
  truncated: boolean;
  /** Pages actually fetched — useful in tests and diagnostics. */
  pageCount: number;
  refetch: () => void;
}

/**
 * Walks a cursor-paginated endpoint to completion (or to `maxPages`).
 *
 * The walk is driven by an effect rather than by recursion inside `queryFn`, so
 * every page lands in the cache as its own entry: React Query can serve what has
 * arrived while the next request is in flight, and a failure part-way leaves the
 * pages already fetched intact instead of discarding the lot.
 */
export function useCursorPages<TRow>({
  queryKey,
  path,
  pageSize = 100,
  enabled = true,
  maxPages = DEFAULT_MAX_CURSOR_PAGES,
  staleTime = 30 * 1000,
  params,
}: UseCursorPagesOptions): CursorPagesResult<TRow> {
  const query = useInfiniteQuery<
    ApiListResponse<TRow>,
    Error,
    InfiniteData<ApiListResponse<TRow>>,
    readonly unknown[],
    string | undefined
  >({
    queryKey,
    enabled,
    staleTime,
    initialPageParam: undefined,
    queryFn: async ({ pageParam }) => {
      const search = new URLSearchParams({ pageSize: String(pageSize), ...(params ?? {}) });
      if (pageParam) search.set('cursor', pageParam);
      return api.get<ApiListResponse<TRow>>(`${path}?${search.toString()}`);
    },
    // `hasMore` is the server's own answer; a `nextCursor` without it is not a
    // licence to keep asking.
    getNextPageParam: (lastPage) =>
      lastPage.data.pagination?.hasMore
        ? (lastPage.data.pagination.nextCursor ?? undefined)
        : undefined,
  });

  const pageCount = query.data?.pages.length ?? 0;
  const capReached = pageCount >= maxPages;
  /*
    A LATER page failing is not `isError`.

    React Query reports `status: 'error'` only when the FIRST page fails; once one
    page has landed the query stays `success`, and a subsequent failure surfaces as
    `isFetchNextPageError`. Two consequences, both of which bite:

    - the walk must STOP, or the effect below sees `hasNextPage` still true with
      nothing in flight and calls `fetchNextPage` again on every render — an
      unbounded retry loop paced only by the round trip;
    - the caller must be TOLD, or the walk halts mid-list and the screen presents a
      partial set as though it were whole, which is the defect this hook exists to
      remove wearing a different number.
  */
  const nextPageFailed = query.isFetchNextPageError;

  // Walk until the server stops offering, the cap intervenes, or a page fails.
  useEffect(() => {
    if (!enabled) return;
    if (!query.hasNextPage || query.isFetchingNextPage || capReached || nextPageFailed) return;
    void query.fetchNextPage();
  }, [
    enabled,
    query.hasNextPage,
    query.isFetchingNextPage,
    capReached,
    nextPageFailed,
    query.fetchNextPage,
    query,
  ]);

  const rows = (query.data?.pages ?? []).flatMap((page) => page.data.items);

  return {
    rows,
    isLoading: query.isLoading,
    isFetchingNextPage: query.isFetchingNextPage,
    isError: query.isError || nextPageFailed,
    hasMore: Boolean(query.hasNextPage) && !capReached && !nextPageFailed,
    truncated: Boolean(query.hasNextPage) && capReached,
    pageCount,
    refetch: () => void query.refetch(),
  };
}
