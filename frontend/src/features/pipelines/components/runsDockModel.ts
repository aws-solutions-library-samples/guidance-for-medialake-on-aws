/**
 * runsDockModel — pure helpers for the canvas Runs dock.
 *
 * The dock lists ONE pipeline's executions and, on select, opens the run as a canvas
 * replay at its as-ran version. Filtering, sorting and paging happen SERVER-SIDE
 * (`GET /pipelines/executions`), so nothing here filters rows: these helpers build the
 * query the server applies, and read the facet counts it returns. Framework-free /
 * unit-testable.
 */

import type { ExecutionFacetsByAxis, ExecutionFilters } from '../api/executions';
import type { Execution, ExecutionStatus } from '../types';

/** The closed status set, in the order the dock offers it. */
export const DOCK_STATUS_VALUES: readonly ExecutionStatus[] = [
  'running',
  'succeeded',
  'failed',
  'timed_out',
  'aborted',
];

export type DockSortOrder = 'desc' | 'asc';

/** Everything the dock lets a user narrow by. Mirrors the Executions page's axes. */
export interface DockQueryInput {
  pipelineId: string;
  statuses: readonly string[];
  /** Absolute bounds from `resolveDateRange` — never a relative preset. */
  rangeBounds: Pick<ExecutionFilters, 'startTimeAfter' | 'startTimeBefore'>;
  includeTest: boolean;
  sortOrder: DockSortOrder;
}

/**
 * The narrowing filters: WHICH runs match, with no ordering.
 *
 * Shared verbatim with the facets query so the stats strip and the status counts
 * describe the rows on screen. Sort is excluded on purpose — reordering the same set
 * must not refetch the counts.
 */
export function dockNarrowingFilters(input: DockQueryInput): ExecutionFilters {
  return {
    pipeline_id: input.pipelineId,
    ...(input.statuses.length > 0 ? { status: input.statuses.join(',') } : {}),
    ...input.rangeBounds,
    ...(input.includeTest ? { include_test: true } : {}),
  };
}

/**
 * The list query: narrowing filters plus a stable server sort.
 *
 * `execution_id` is the tie-break so runs started in the same instant keep a defined
 * order across pages (the API appends its own unique key on top for cursor stability).
 */
export function dockListFilters(input: DockQueryInput): ExecutionFilters {
  return {
    ...dockNarrowingFilters(input),
    sort_by: 'start_time',
    sort_order: input.sortOrder,
    secondary_sort_by: 'execution_id',
    secondary_sort_order: input.sortOrder,
  };
}

export interface DockStats {
  /** `null` until the facet has loaded — "unknown", not zero. */
  total: number | null;
  byStatus: Partial<Record<ExecutionStatus, number>>;
}

/**
 * Counts for the stats strip, from the status facet.
 *
 * The facet counts each axis as if its own selection were not applied, so these are
 * the totals for the pipeline + date range + test scope — which is what lets the strip
 * double as a status picker without its numbers collapsing to the selection.
 */
export function dockStats(facets: ExecutionFacetsByAxis | undefined): DockStats {
  const status = facets?.status;
  if (!status) return { total: null, byStatus: {} };
  const byStatus: Partial<Record<ExecutionStatus, number>> = {};
  let total = 0;
  for (const value of DOCK_STATUS_VALUES) {
    // A status with no bucket is ZERO: the set is closed and small enough that the
    // aggregation is complete, so a missing bucket genuinely means none.
    const count = status.values.find((entry) => entry.value === value)?.count ?? 0;
    byStatus[value] = count;
    total += count;
  }
  return { total, byStatus };
}

/**
 * How many runs the LIST holds, for the header count.
 *
 * Not `stats.total`: the status facet ignores its own selection, so with "Failed"
 * picked it still totals every status. The list's size is the selected buckets' sum.
 */
export function dockMatchingCount(stats: DockStats, statuses: readonly string[]): number | null {
  if (stats.total === null) return null;
  if (statuses.length === 0) return stats.total;
  return statuses.reduce(
    (sum, status) => sum + (stats.byStatus[status as ExecutionStatus] ?? 0),
    0
  );
}

/**
 * Elapsed seconds for a row: the stored duration once terminal, otherwise wall clock
 * since start (a running run has no `durationSeconds` yet). `now` is injected so the
 * running case is testable.
 */
export function runDurationSeconds(run: Execution, now: number = Date.now()): number | null {
  if (typeof run.durationSeconds === 'number' && Number.isFinite(run.durationSeconds)) {
    return run.durationSeconds;
  }
  const start = Date.parse(run.startTime ?? '');
  if (Number.isNaN(start)) return null;
  const end = run.endTime ? Date.parse(run.endTime) : now;
  if (Number.isNaN(end)) return null;
  return Math.max(0, Math.round((end - start) / 1000));
}

/** Cold runs are retrievable by reference but not listed in the dock (Hot-Window only). */
export function isListableInDock(run: Execution & { cold?: boolean }): boolean {
  return !run.cold;
}
