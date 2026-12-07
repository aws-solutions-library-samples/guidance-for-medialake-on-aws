/**
 * Data Grid — URL write-back hook (P2).
 *
 * Mirrors a grid's sort + column-filter state into the URL (debounced), using a
 * `GridSearchAdapter` from `createGridSearchSchema`. The READ side is the
 * consumer's job: parse the initial URL once and seed the grid via
 * `initialSorting` / `initialColumnFilters`. Selection is ephemeral and is
 * never synced.
 *
 * The consumer supplies `navigate` (typically wrapping TanStack Router's
 * `navigate({ search })`) so this hook stays router-agnostic and testable.
 */

import { useEffect, useRef } from 'react';
import type { ColumnFiltersState, SortingState } from '@tanstack/react-table';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import type { GridSearchAdapter } from './grid-search-schema';

export interface UseGridUrlSyncOptions {
  sorting: SortingState;
  columnFilters: ColumnFiltersState;
  adapter: GridSearchAdapter;
  /** Apply the serialized params to the URL (e.g. `(search) => navigate({ search })`). */
  navigate: (search: Record<string, string>) => void;
  /** Debounce window so rapid changes don't fight 60fps. Default 300ms. */
  delayMs?: number;
}

export function useGridUrlSync({
  sorting,
  columnFilters,
  adapter,
  navigate,
  delayMs = 300,
}: UseGridUrlSyncOptions): void {
  // Serialize to a stable string key so we only navigate on a real value change.
  const key = JSON.stringify(adapter.serialize({ sorting, columnFilters }));
  const debouncedKey = useDebouncedValue(key, delayMs);

  // Keep the latest `navigate` without it being a sync-effect dependency (the
  // consumer may pass a fresh function each render).
  const navigateRef = useRef(navigate);
  useEffect(() => {
    navigateRef.current = navigate;
  });

  // Skip the initial mount so we don't clobber an inbound (shared) URL on load.
  const mounted = useRef(false);

  useEffect(() => {
    if (!mounted.current) {
      mounted.current = true;
      return;
    }
    navigateRef.current(JSON.parse(debouncedKey) as Record<string, string>);
  }, [debouncedKey]);
}
