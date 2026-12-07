/**
 * Deep-link load-around for the Activity tab.
 *
 * The Activity read has no "around this row" parameter, so a `?activity=` link to a row
 * beyond the first page is found by paging older, bounded. When the row is not in the
 * filtered feed, the unfiltered feed is searched the same way, which tells the two
 * "not there" cases apart:
 *
 * - `filtered`    the row exists, the current filters hide it;
 * - `unavailable` the whole feed was read to its end and the row is not in it (purged);
 * - `too-far`     the bound ran out first, so the row may be further back.
 */

import { useEffect, useState } from 'react';
import { fetchActivityPage, type ActivityFilters, type ActivityPage } from './lifecycle';

/** Most pages read looking for one row (50 rows each, so 1000 rows). */
export const LOAD_AROUND_MAX_PAGES = 20;

export type FocusStatus = 'idle' | 'searching' | 'found' | 'filtered' | 'unavailable' | 'too-far';

/** True when any filter narrows the feed. */
export function hasActiveFilters(filters: ActivityFilters): boolean {
  return Boolean(
    filters.kind?.length ||
    filters.actorType ||
    filters.runId ||
    filters.batchId ||
    filters.from ||
    filters.to
  );
}

/** Search the unfiltered feed for a row, bounded; the outcome says why it was not found. */
export async function probeUnfiltered(
  entityId: string,
  activityId: string,
  maxPages: number = LOAD_AROUND_MAX_PAGES,
  fetchPage: (cursor: string | null) => Promise<ActivityPage> = (cursor) =>
    fetchActivityPage(entityId, {}, cursor)
): Promise<'filtered' | 'unavailable' | 'too-far'> {
  let cursor: string | null = null;
  for (let i = 0; i < maxPages; i += 1) {
    const page = await fetchPage(cursor);
    if (page.items.some((row) => row.activityId === activityId)) return 'filtered';
    if (!page.nextCursor) return 'unavailable';
    cursor = page.nextCursor;
  }
  return 'too-far';
}

export interface LoadAroundInput {
  entityId: string;
  activityId: string | null;
  filters: ActivityFilters;
  /** The filtered feed's state, from `useEntityActivity`. */
  found: boolean;
  isPending: boolean;
  isError: boolean;
  isFetchingNextPage: boolean;
  hasNextPage: boolean;
  pageCount: number;
  fetchNextPage: () => unknown;
  maxPages?: number;
}

/**
 * Keeps loading older pages until the focused row appears or the bound is reached,
 * then classifies a miss. Returns the status for the panel's message.
 */
export function useLoadAround(input: LoadAroundInput): FocusStatus {
  const {
    entityId,
    activityId,
    filters,
    found,
    isPending,
    isError,
    isFetchingNextPage,
    hasNextPage,
    pageCount,
    fetchNextPage,
    maxPages = LOAD_AROUND_MAX_PAGES,
  } = input;
  const [probe, setProbe] = useState<{
    key: string;
    status: 'filtered' | 'unavailable' | 'too-far';
  } | null>(null);
  const filterKey = JSON.stringify(filters);
  const probeKey = `${entityId}|${activityId}|${filterKey}`;

  const exhausted = !isPending && !isError && !hasNextPage;
  const boundReached = !isPending && hasNextPage && pageCount >= maxPages;
  const searching =
    Boolean(activityId) && !found && !isPending && !isError && !exhausted && !boundReached;

  useEffect(() => {
    if (searching && !isFetchingNextPage) void fetchNextPage();
  }, [searching, isFetchingNextPage, fetchNextPage, pageCount]);

  const filtering = hasActiveFilters(filters);
  const needsProbe = Boolean(activityId) && !found && (exhausted || boundReached);
  useEffect(() => {
    if (!needsProbe || !activityId) return undefined;
    // With no filters the feed IS the unfiltered feed: nothing to probe.
    if (!filtering) return undefined;
    let cancelled = false;
    probeUnfiltered(entityId, activityId, maxPages)
      .then((status) => {
        if (!cancelled) setProbe({ key: probeKey, status });
      })
      .catch(() => {
        if (!cancelled) setProbe({ key: probeKey, status: 'too-far' });
      });
    return () => {
      cancelled = true;
    };
    // `filters` is represented by `filterKey` inside `probeKey`.
  }, [needsProbe, filtering, probeKey, entityId, activityId, maxPages]);

  if (!activityId) return 'idle';
  if (found) return 'found';
  if (isPending || searching) return 'searching';
  if (isError) return 'idle';
  if (!filtering) return exhausted ? 'unavailable' : 'too-far';
  if (!probe || probe.key !== probeKey) return 'searching';
  // A row the filters hide is only provably hidden once the filtered feed was read to its end.
  return probe.status === 'filtered' && !exhausted ? 'too-far' : probe.status;
}
