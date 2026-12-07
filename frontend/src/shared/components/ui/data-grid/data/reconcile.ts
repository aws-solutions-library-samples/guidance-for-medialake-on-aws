/**
 * Data Grid — optimistic cache reconcilers.
 *
 * Pure helpers that transform a React-Query `InfiniteData<ApiListResponse<T>>`
 * cache (the shape the grid's server mode renders from). The factory's existing
 * `setQueriesData<TEntity[]>` optimistic paths operate on flat arrays and
 * silently NO-OP against the infinite cache — these close that gap so optimistic
 * insert/edit/delete actually appear in a server-mode grid.
 *
 * All functions are pure and identity-preserving on non-matching rows.
 */

import type { InfiniteData } from '@tanstack/react-query';
import type { ApiListResponse } from '@/shared/api';
import type { RowRuntimeState } from '../types';

export type InfiniteList<T> = InfiniteData<ApiListResponse<T>>;
type GetId<T> = (item: T) => string;

function mapItems<T>(
  data: InfiniteList<T>,
  fn: (items: T[], pageIndex: number) => T[]
): InfiniteList<T> {
  return {
    ...data,
    pages: data.pages.map((page, i) => ({
      ...page,
      data: { ...page.data, items: fn(page.data.items, i) },
    })),
  };
}

/** Optimistically add a row to the first (default) or last page. */
export function insertRow<T>(
  data: InfiniteList<T>,
  item: T,
  position: 'start' | 'end' = 'start'
): InfiniteList<T> {
  if (!data.pages.length) return data;
  const target = position === 'start' ? 0 : data.pages.length - 1;
  return mapItems(data, (items, i) =>
    i !== target ? items : position === 'start' ? [item, ...items] : [...items, item]
  );
}

/** Remove every row whose id matches (across all pages). */
export function removeById<T>(data: InfiniteList<T>, id: string, getId: GetId<T>): InfiniteList<T> {
  return mapItems(data, (items) => items.filter((it) => getId(it) !== id));
}

/** Shallow-merge a patch into the row with the matching id. */
export function patchById<T>(
  data: InfiniteList<T>,
  id: string,
  patch: Partial<T>,
  getId: GetId<T>
): InfiniteList<T> {
  return mapItems(data, (items) =>
    items.map((it) => (getId(it) === id ? { ...it, ...patch } : it))
  );
}

/** Replace a temp/optimistic row with the server-returned row (id swap on success). */
export function reconcileId<T>(
  data: InfiniteList<T>,
  tempId: string,
  serverItem: T,
  getId: GetId<T>
): InfiniteList<T> {
  return mapItems(data, (items) => items.map((it) => (getId(it) === tempId ? serverItem : it)));
}

/**
 * Build a `getRowState` from a map of pending mutations keyed by row id — wires
 * the optimistic `data-row-state` affordance both bodies already render.
 */
export function rowStateFromPending<T>(
  pending: ReadonlyMap<string, RowRuntimeState>,
  getId: GetId<T>
): (row: T) => RowRuntimeState | undefined {
  return (row) => pending.get(getId(row));
}
