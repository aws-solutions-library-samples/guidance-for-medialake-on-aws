/**
 * Optimistic item counts after an add or remove.
 *
 * The server's rollup of a collection's counts lags the write by about a second, so a refetch
 * right after a write can still return the old numbers. The write response says exactly how
 * many items were added or removed, so the cached counts move by that amount at once and the
 * authoritative refetch follows after `COUNTS_SETTLE_MS`:
 *
 * - the collection's own `itemCount` and `subtreeItemCount` change by the delta;
 * - every cached ancestor of it (its `path`, known from the cached detail) changes `subtreeItemCount` only;
 * - the detail record and every list that holds the row are patched: the main lists, children,
 *   favorites and orphans. `asOf` is left alone, because it is the server's timestamp.
 */

import type { QueryClient } from '@tanstack/react-query';
import type { Collection } from '../types';
import { collectionKeys } from './keys';

/** How long to wait before the authoritative refetch of counts. */
export const COUNTS_SETTLE_MS = 1500;

/**
 * The row after the write: its own counts or, for an ancestor of the collection, the subtree
 * count only. `ancestorIds` is the collection's `path`; a row that is neither is returned as is.
 */
export function withItemDelta(
  row: Collection,
  collectionId: string,
  delta: number,
  ancestorIds: readonly string[] = []
): Collection {
  if (delta === 0) return row;
  const own = row.id === collectionId;
  if (!own && !ancestorIds.includes(row.id)) return row;
  const counts = row.counts;
  return {
    ...row,
    counts: {
      ...counts,
      itemCount: own ? Math.max(0, counts.itemCount + delta) : counts.itemCount,
      subtreeItemCount: Math.max(0, counts.subtreeItemCount + delta),
    },
  };
}

function isCollectionRow(value: unknown): value is Collection {
  const row = value as Collection | null;
  return Boolean(row && typeof row === 'object' && 'counts' in row && Array.isArray(row.path));
}

interface PageLike {
  data?: { items?: unknown[] };
}

/** Patch whatever shape a cached list has: an infinite query of pages, or a plain array. */
function patchListData(
  old: unknown,
  collectionId: string,
  delta: number,
  ancestorIds: readonly string[]
): unknown {
  if (Array.isArray(old)) {
    return old.map((row) =>
      isCollectionRow(row) ? withItemDelta(row, collectionId, delta, ancestorIds) : row
    );
  }
  const pages = (old as { pages?: PageLike[] } | undefined)?.pages;
  if (!Array.isArray(pages)) return old;
  return {
    ...(old as object),
    pages: pages.map((page) =>
      Array.isArray(page?.data?.items)
        ? {
            ...page,
            data: {
              ...page.data,
              items: page.data!.items!.map((row) =>
                isCollectionRow(row) ? withItemDelta(row, collectionId, delta, ancestorIds) : row
              ),
            },
          }
        : page
    ),
  };
}

/** Move the cached counts by `delta` items on `collectionId`. A zero delta does nothing. */
export function applyItemCountDelta(
  queryClient: QueryClient,
  collectionId: string,
  delta: number
): void {
  if (delta === 0) return;
  const known = queryClient.getQueryData<Collection>(collectionKeys.detail(collectionId));
  const ancestorIds = known && isCollectionRow(known) ? known.path : [];
  queryClient.setQueryData<Collection | undefined>(collectionKeys.detail(collectionId), (old) =>
    old && isCollectionRow(old) ? withItemDelta(old, collectionId, delta, ancestorIds) : old
  );
  for (const queryKey of [
    collectionKeys.lists(),
    collectionKeys.allChildren(),
    collectionKeys.favorites(),
    collectionKeys.orphaned(),
  ]) {
    queryClient.setQueriesData({ queryKey }, (old: unknown) =>
      patchListData(old, collectionId, delta, ancestorIds)
    );
  }
}
