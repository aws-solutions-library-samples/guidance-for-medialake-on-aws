/**
 * `useCursorInfiniteList` — page a cursor-paginated list endpoint ON DEMAND.
 *
 * ## The gap this fills
 *
 * The API layer already reads cursors correctly in two places and the data grid already
 * consumes cursor pages in a third:
 *
 * * `createResourceHooks` / `createNestedResourceHooks` expose `useInfiniteList`, but both
 *   constrain `TEntity extends BaseEntity` — an `id`-bearing record with CRUD and
 *   optimistic-update machinery attached.
 * * {@link useCursorPages} walks a list to the END in one go, for screens that render
 *   everything they fetched.
 * * The grid's `useInfiniteListAdapter` + `LoadMore` render a load-more control, a
 *   fetching spinner and an inline retry — given an infinite query to drive them.
 *
 * What was missing is the middle case: a list whose payload is NOT a `BaseEntity`, read a
 * page at a time because the reader asked for more. An invocation record is exactly that —
 * a fact keyed by `invocation_id`, with no CRUD surface and no optimistic updates. So the
 * hooks that read one were hand-rolled as
 *
 * ```ts
 * queryFn: async () => (await api.get<ApiListResponse<T>>(path)).data.items
 * ```
 *
 * which is the truncation bug class {@link useCursorPages} documents: `pagination` is
 * discarded, the list silently stops at one page, and the screen looks complete. This is
 * the primitive those hooks can adopt instead, so "offer the next page" stops being
 * something each caller reimplements.
 *
 * ## Why it returns React Query's result unchanged
 *
 * The return value is structurally assignable to the grid's `InfiniteListQueryLike`, so a
 * caller hands it straight to `useInfiniteListAdapter` and the grid's existing load-more
 * UI works with no per-feature button. Wrapping it in a bespoke facade is what produced
 * duplicate, less capable controls in the first place.
 *
 * @example
 * ```ts
 * const query = useCursorInfiniteList<InvocationRecord>({
 *   queryKey: ['models', 'invocations', filters],
 *   fetchPage: (cursor) => fetchInvocationPage(filters, cursor),
 * });
 * const server = useInfiniteListAdapter(query);
 * const grid = useDataGrid({ columns, server, getRowId: (r) => r.invocationId });
 * ```
 *
 * @module shared/api/useCursorInfiniteList
 */

import { useInfiniteQuery, type InfiniteData } from '@tanstack/react-query';
import type { ApiError } from './errors';
import type { CursorPagination, ResponseMeta } from './types';

/**
 * One page, generic in its meta.
 *
 * `ApiListResponse<T>` is assignable to this, so an endpoint with nothing to say beyond the
 * standard envelope needs no extra type. The parameter exists because a domain's meta is
 * often the point — a tiered list's `searchedTier` is what stops cold rows being presented
 * as live — and `ResponseMeta` requires transport fields (`correlationId`, `timestamp`) that
 * a domain payload has no business inventing.
 */
export interface CursorListPage<T, TMeta = ResponseMeta> {
  data: { items: T[]; pagination: CursorPagination };
  meta?: TMeta;
}

export interface CursorInfiniteListOptions<T, TMeta = ResponseMeta> {
  /**
   * Cache identity for the list. `'infinite'` is appended so a paged read cannot collide
   * with a single-page read of the same filters.
   */
  queryKey: readonly unknown[];
  /**
   * Fetches one page. Receives the resume cursor for every page after the first, and
   * `undefined` for the first — so the caller owns the URL and its query-parameter
   * vocabulary (`limit` vs `pageSize`, extra filters, a tier) and this hook owns only the
   * cursor protocol.
   */
  fetchPage: (cursor?: string) => Promise<CursorListPage<T, TMeta>>;
  /** Skip the read entirely (e.g. a filter the user has not finished choosing). */
  enabled?: boolean;
  /**
   * How long a page stays fresh. Worth setting per rung when pages get more expensive with
   * depth: an immutable archived record does not go stale the way a live one does, so
   * re-reading it spends money to receive the same answer.
   */
  staleTime?: number;
  /**
   * Whether returning to the tab re-reads the list. Worth turning OFF for a rung whose
   * answer cannot have changed and whose read is billed — an idle tab should not accrue
   * scan cost.
   */
  refetchOnWindowFocus?: boolean;
  /** Overrides the client's retry decision for this list (see `shouldRetryQuery`). */
  retry?: (failureCount: number, error: ApiError) => boolean;
  /** Milliseconds to wait before retry number `attempt` (0-based). */
  retryDelay?: (attempt: number) => number;
}

/**
 * Whether another page exists, read from the envelope in ONE place.
 *
 * Gated on `hasMore` rather than on the mere presence of `nextCursor`, because a backend
 * that returns the cursor of the page it just served — with `hasMore: false` — would
 * otherwise be paged forever, re-fetching the tail. `hasMore` is the authoritative field
 * and `encode_cursor`'s callers set it deliberately.
 */
function nextCursorOf<T, TMeta>(lastPage: CursorListPage<T, TMeta>): string | undefined {
  // `data` itself is read defensively, not just `pagination`. This runs inside
  // `getNextPageParam`, where a throw is not contained by the query's error state — it
  // propagates as a render error and takes down the whole surface. A page whose shape we do
  // not recognise means we have nothing to resume from, which is the end of the list, so
  // that is what we report.
  const pagination = lastPage?.data?.pagination;
  if (!pagination?.hasMore) return undefined;
  return pagination.nextCursor ?? undefined;
}

export function useCursorInfiniteList<T, TMeta = ResponseMeta>({
  queryKey,
  fetchPage,
  enabled = true,
  staleTime,
  refetchOnWindowFocus,
  retry,
  retryDelay,
}: CursorInfiniteListOptions<T, TMeta>) {
  return useInfiniteQuery<
    CursorListPage<T, TMeta>,
    ApiError,
    InfiniteData<CursorListPage<T, TMeta>>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: [...queryKey, 'infinite'] as const,
    queryFn: ({ pageParam }) => fetchPage(pageParam),
    getNextPageParam: nextCursorOf,
    initialPageParam: undefined,
    enabled,
    staleTime,
    refetchOnWindowFocus,
    ...(retry ? { retry } : {}),
    ...(retryDelay ? { retryDelay } : {}),
  });
}

/**
 * The response meta of the LATEST page.
 *
 * Meta describes the answer, not the accumulation: which tier served it, what window it
 * covered, whether a deeper rung is reachable. Taking it from the newest page keeps a
 * provenance notice honest as the reader pages — and taking it from the FIRST page would
 * freeze that notice at whatever the opening request happened to report.
 */
export function latestMeta<T, TMeta = ResponseMeta>(
  data?: InfiniteData<CursorListPage<T, TMeta>>
): TMeta | undefined {
  if (!data?.pages.length) return undefined;
  return data.pages[data.pages.length - 1].meta;
}
