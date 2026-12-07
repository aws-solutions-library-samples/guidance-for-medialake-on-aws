/**
 * useInfiniteScrollTrigger — virtualizer-driven load-more.
 *
 * No IntersectionObserver: the virtualizer already knows which rows are
 * visible. When the last virtual row index reaches rows-1-threshold, fetch
 * the next page (guarded against duplicate fetches while one is in flight).
 *
 * Pure predicate exported for property tests.
 */

import { useEffect } from 'react';
import { LOAD_MORE_THRESHOLD } from './constants';

/** True when the last visible row is within `threshold` rows of the end. */
export function shouldLoadMore(options: {
  lastVisibleRowIndex: number | undefined;
  rowCount: number;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  threshold?: number;
}): boolean {
  const {
    lastVisibleRowIndex,
    rowCount,
    hasNextPage,
    isFetchingNextPage,
    threshold = LOAD_MORE_THRESHOLD,
  } = options;
  if (lastVisibleRowIndex === undefined) return false;
  if (!hasNextPage || isFetchingNextPage) return false;
  if (rowCount <= 0) return false;
  return lastVisibleRowIndex >= rowCount - 1 - threshold;
}

export function useInfiniteScrollTrigger(options: {
  lastVisibleRowIndex: number | undefined;
  rowCount: number;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  onLoadMore?: () => void;
}): void {
  const { lastVisibleRowIndex, rowCount, hasNextPage, isFetchingNextPage, onLoadMore } = options;

  useEffect(() => {
    if (!onLoadMore) return;
    if (shouldLoadMore({ lastVisibleRowIndex, rowCount, hasNextPage, isFetchingNextPage })) {
      onLoadMore();
    }
  }, [lastVisibleRowIndex, rowCount, hasNextPage, isFetchingNextPage, onLoadMore]);
}
