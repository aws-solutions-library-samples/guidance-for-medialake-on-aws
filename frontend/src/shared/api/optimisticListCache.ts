/**
 * Optimistic List Cache Helpers
 *
 * Shared utilities that keep React Query list caches consistent with the
 * acting user's own create / update / delete actions BEFORE the server's
 * read store (OpenSearch) has projected the change.
 *
 * **Why this exists**
 *
 * In Media Lake, list/search reads are served from OpenSearch, which is
 * projected asynchronously from DynamoDB (~1-2s lag). Writes return the
 * authoritative entity immediately. To give the acting user read-your-writes
 * semantics we mutate the list cache locally with the authoritative entity and
 * then reconcile with the server AFTER the projection SLA, instead of
 * invalidating immediately (which would refetch the lagging store and make the
 * just-written row flicker / disappear / reappear).
 *
 * These helpers are intentionally framework-agnostic over the cache *shape*:
 * they transparently handle BOTH list cache shapes used by the hook factories:
 *
 * 1. Flat array — `TEntity[]` (produced by `useList` / `useQuery`)
 * 2. Infinite   — `InfiniteData<ApiListResponse<TEntity>>` where each page is
 *    `{ data: { items: TEntity[]; pagination } }` (produced by
 *    `useInfiniteList` / `useInfiniteQuery`)
 */

import type { InfiniteData, QueryClient } from '@tanstack/react-query';
import type { ApiListResponse } from './types';

// Constants

/**
 * Default delay (ms) before reconciling list caches with the server after a
 * mutation. Must comfortably exceed the read-store projection SLA (~1-2s) so
 * the reconciling refetch does not race the projection and revert the
 * optimistic change.
 */
export const DEFAULT_RECONCILE_DELAY_MS = 2500;

/**
 * Filter keys that describe pagination / sorting / free-text search rather than
 * an entity attribute. The default filter matcher ignores these because they
 * cannot be evaluated against a single entity.
 */
const NON_ENTITY_FILTER_KEYS = new Set([
  'pageSize',
  'page',
  'limit',
  'offset',
  'cursor',
  'sortBy',
  'sortOrder',
  'orderBy',
  'order',
  'sort',
  'search',
  'q',
  'query',
]);

// Type Guards & Accessors

/** Narrow an unknown value to a plain (non-array) object. */
export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Detect the InfiniteData cache shape produced by `useInfiniteQuery`.
 * Requires both `pages` and `pageParams` arrays to avoid false positives.
 */
export function isInfiniteListData<TEntity>(
  data: unknown
): data is InfiniteData<ApiListResponse<TEntity>> {
  return (
    isPlainObject(data) &&
    Array.isArray((data as { pages?: unknown }).pages) &&
    Array.isArray((data as { pageParams?: unknown }).pageParams)
  );
}

/** Read the cache-key value for an entity using the configured key field. */
export function getEntityKey(entity: unknown, keyField: string): string | undefined {
  if (!isPlainObject(entity)) return undefined;
  const value = entity[keyField];
  return value === undefined || value === null ? undefined : String(value);
}

/**
 * Extract the filters object embedded in a list query key.
 *
 * List keys are shaped `[...prefix, 'list', filters]` (and additionally
 * `'infinite'` for infinite queries). The filters object is the only plain
 * object in the key, so we return the first one found. Defaults to `{}`.
 */
export function extractFiltersFromKey(queryKey: readonly unknown[]): Record<string, unknown> {
  const found = queryKey.find((segment) => isPlainObject(segment));
  return (found as Record<string, unknown> | undefined) ?? {};
}

// Shape-agnostic items transform

/**
 * Apply an items transform to a list cache entry, supporting all list cache
 * shapes used across the app:
 *
 * 1. flat array — `TEntity[]` (factory `useList`)
 * 2. infinite   — `InfiniteData<ApiListResponse<TEntity>>` (factory `useInfiniteList`)
 * 3. single page — a bare `ApiListResponse<TEntity>` i.e. `{ data: { items } }`
 *    (bespoke hooks that cache the raw response, e.g. the users-admin list and
 *    notifications)
 *
 * Returns the original reference for empty / unrecognized shapes so unrelated
 * caches are never corrupted.
 *
 * @param data - The raw cache value (flat array, InfiniteData, single-page
 *   ApiListResponse, or nullish)
 * @param transformItems - Maps a page's items to the next items. `pageIndex`
 *   is 0 for the flat array and single-page shapes, and the page index for
 *   infinite data, allowing callers to treat the first page specially (e.g.
 *   insert at top).
 */
export function transformListCache<TEntity>(
  data: unknown,
  transformItems: (items: TEntity[], pageIndex: number) => TEntity[]
): unknown {
  if (data === null || data === undefined) return data;

  if (isInfiniteListData<TEntity>(data)) {
    return {
      ...data,
      pages: data.pages.map((page, pageIndex) => {
        const items = page?.data?.items;
        if (!Array.isArray(items)) return page;
        return {
          ...page,
          data: { ...page.data, items: transformItems(items, pageIndex) },
        };
      }),
    };
  }

  if (Array.isArray(data)) {
    return transformItems(data as TEntity[], 0);
  }

  // Single-page ApiListResponse: `{ data: { items, pagination }, meta? }`.
  if (
    isPlainObject(data) &&
    isPlainObject((data as { data?: unknown }).data) &&
    Array.isArray((data as { data: { items?: unknown } }).data.items)
  ) {
    const response = data as { data: { items: TEntity[] } };
    return {
      ...response,
      data: { ...response.data, items: transformItems(response.data.items, 0) },
    };
  }

  // Unknown shape — leave untouched.
  return data;
}

// Filter matching

/**
 * Default heuristic deciding whether a newly-created entity belongs in a list
 * view with the given filters. Used to avoid injecting a row into a view it
 * clearly does not match (e.g. a new `organization` into a `type=person` view).
 *
 * Conservative by design: a filter only excludes the entity when the entity
 * exposes the same field and the values disagree. Pagination / sort / search
 * keys and operator-object filters are ignored (cannot be cheaply evaluated),
 * so the entity is inserted — count/facet drift for ~2s is acceptable.
 */
export function defaultMatchesFilter(entity: unknown, filters: Record<string, unknown>): boolean {
  if (!isPlainObject(entity) || !isPlainObject(filters)) return true;

  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue;
    if (NON_ENTITY_FILTER_KEYS.has(key)) continue;
    if (!(key in entity)) continue;

    const entityValue = entity[key];

    if (Array.isArray(value)) {
      // Filter is a set of allowed values (e.g. type=[person,team]).
      const allowed = value.map((candidate) => String(candidate));
      if (!allowed.includes(String(entityValue))) return false;
    } else if (isPlainObject(value)) {
      // Operator object (e.g. { operator: 'gte', value }) — do not block.
      continue;
    } else if (String(entityValue) !== String(value)) {
      return false;
    }
  }

  return true;
}

// Insert

/**
 * Options controlling optimistic list insertion on create.
 */
export interface InsertEntityOptions<TEntity, TFilters> {
  /** Entity key field used for de-duplication (default resolved by caller). */
  keyField: string;
  /**
   * Decide whether the entity belongs in a list view with the given filters.
   * Defaults to {@link defaultMatchesFilter}.
   */
  matchesFilter?: (entity: TEntity, filters: TFilters) => boolean;
  /**
   * Optional comparator to position the inserted row within the first page /
   * flat array. When omitted the entity is prepended (top) — correct for
   * recency-sorted lists. Return < 0 when `a` should sort before `b`.
   */
  comparator?: (a: TEntity, b: TEntity, filters: TFilters) => number;
}

/** Insert `entity` into a single items array, de-duping by key. */
function insertPositioned<TEntity, TFilters>(
  items: TEntity[],
  entity: TEntity,
  keyField: string,
  filters: TFilters,
  comparator?: (a: TEntity, b: TEntity, filters: TFilters) => number
): TEntity[] {
  const entityKey = getEntityKey(entity, keyField);
  const deduped = entityKey
    ? items.filter((item) => getEntityKey(item, keyField) !== entityKey)
    : items.slice();

  if (!comparator) {
    return [entity, ...deduped];
  }

  let index = deduped.findIndex((item) => comparator(entity, item, filters) < 0);
  if (index < 0) index = deduped.length;
  return [...deduped.slice(0, index), entity, ...deduped.slice(index)];
}

/**
 * Insert an authoritative (server-returned) entity into every matching list
 * cache, handling both flat and infinite shapes.
 *
 * - Inserts into the first page / flat array (top by default, or via comparator).
 * - De-dupes by `keyField` across ALL pages so a later reconcile cannot double
 *   the row.
 * - Skips list views whose filters the entity does not match.
 */
export function insertEntityIntoLists<TEntity, TFilters = Record<string, unknown>>(
  queryClient: QueryClient,
  listsKey: readonly unknown[],
  entity: TEntity,
  options: InsertEntityOptions<TEntity, TFilters>
): void {
  const { keyField, matchesFilter, comparator } = options;
  const entityKey = getEntityKey(entity, keyField);
  const entries = queryClient.getQueriesData({ queryKey: listsKey });

  for (const [queryKey, data] of entries) {
    if (data === null || data === undefined) continue;

    const filters = extractFiltersFromKey(queryKey);
    const matches = matchesFilter
      ? matchesFilter(entity, filters as TFilters)
      : defaultMatchesFilter(entity, filters);
    if (!matches) continue;

    const next = transformListCache<TEntity>(data, (items, pageIndex) => {
      if (pageIndex === 0) {
        return insertPositioned(items, entity, keyField, filters as TFilters, comparator);
      }
      // De-dupe on subsequent pages so reconcile can't surface a duplicate.
      return entityKey ? items.filter((item) => getEntityKey(item, keyField) !== entityKey) : items;
    });

    queryClient.setQueryData(queryKey, next);
  }
}

// Remove

/**
 * Remove an entity (by id) from every list cache, handling both flat and
 * infinite shapes across all pages.
 */
export function removeEntityFromLists<TEntity>(
  queryClient: QueryClient,
  listsKey: readonly unknown[],
  id: string,
  keyField: string
): void {
  const target = String(id);
  queryClient.setQueriesData({ queryKey: listsKey }, (old: unknown) =>
    transformListCache<TEntity>(old, (items) =>
      items.filter((item) => getEntityKey(item, keyField) !== target)
    )
  );
}

// Patch

/**
 * Patch matching rows (by id) in every list cache, handling both flat and
 * infinite shapes. `patch` may be a partial entity (merged) or a replacer
 * function (e.g. to swap in the authoritative server entity).
 */
export function patchEntityInLists<TEntity>(
  queryClient: QueryClient,
  listsKey: readonly unknown[],
  id: string,
  patch: Partial<TEntity> | ((entity: TEntity) => TEntity),
  keyField: string
): void {
  const target = String(id);
  queryClient.setQueriesData({ queryKey: listsKey }, (old: unknown) =>
    transformListCache<TEntity>(old, (items) =>
      items.map((item) => {
        if (getEntityKey(item, keyField) !== target) return item;
        return typeof patch === 'function'
          ? (patch as (entity: TEntity) => TEntity)(item)
          : { ...item, ...patch };
      })
    )
  );
}

// Snapshot / Restore (rollback support)

/**
 * Snapshot all list caches matching `listsKey` for later rollback. The raw
 * cache values are captured untouched, so this works for both shapes.
 */
export function snapshotLists(
  queryClient: QueryClient,
  listsKey: readonly unknown[]
): Array<[readonly unknown[], unknown]> {
  return queryClient.getQueriesData({ queryKey: listsKey });
}

/** Restore list caches from a {@link snapshotLists} result. */
export function restoreLists(
  queryClient: QueryClient,
  snapshot: Array<[readonly unknown[], unknown]> | undefined
): void {
  if (!snapshot) return;
  for (const [queryKey, data] of snapshot) {
    queryClient.setQueryData(queryKey, data);
  }
}

// Delayed reconcile

/**
 * Schedule a list reconcile (invalidate + refetch of active queries) after a
 * delay that exceeds the read-store projection SLA. This replaces an immediate
 * invalidate so the refetch reflects the now-projected change instead of
 * racing it.
 *
 * @returns the timer handle so callers may cancel it if needed.
 */
export function scheduleListReconcile(
  queryClient: QueryClient,
  listsKey: readonly unknown[],
  delayMs: number = DEFAULT_RECONCILE_DELAY_MS
): ReturnType<typeof setTimeout> {
  return setTimeout(() => {
    void queryClient.invalidateQueries({ queryKey: listsKey });
  }, delayMs);
}
