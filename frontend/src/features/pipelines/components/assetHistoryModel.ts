/**
 * assetHistoryModel — pure helpers for the asset Pipelines tab.
 *
 * Splits an asset's executions into the live "Now Processing" set (running) and
 * newest-first History (terminal), and derives the in/out direction of the asset
 * in each run. Framework-free so it's unit-testable without rendering.
 */

import type { Execution } from '../types';

export interface AssetExecutionRow extends Execution {
  /** Was this asset an input (consumed) or produced (output) of the run? */
  direction: 'in' | 'out' | 'both';
}

/** Direction of an asset within an execution, from its input/produced sets. */
export function assetDirection(
  assetId: string,
  inputAssetIds: string[],
  producedAssetIds: string[]
): 'in' | 'out' | 'both' {
  const isIn = inputAssetIds.includes(assetId);
  const isOut = producedAssetIds.includes(assetId);
  if (isIn && isOut) return 'both';
  return isOut ? 'out' : 'in';
}

/** The active (running) executions processing this asset now. */
export function nowProcessing(executions: Execution[]): Execution[] {
  return executions.filter((e) => e.status === 'running');
}

/** Terminal executions, newest-first, for the History section. */
export function history(executions: Execution[]): Execution[] {
  return executions
    .filter((e) => e.status !== 'running')
    .slice()
    .sort((a, b) => (b.startTime ?? '').localeCompare(a.startTime ?? ''));
}

/** Empty state when the asset has no pipeline activity at all. */
export function isEmpty(executions: Execution[]): boolean {
  return executions.length === 0;
}

/**
 * The one run whose produced list should start expanded.
 *
 * A live run outranks any finished one — something happening now is the reason
 * you opened the tab — and otherwise it is the newest terminal run, which
 * {@link history} has already sorted to the front. Returns null for no runs.
 *
 * Exists as a function so "newest" has ONE definition: the tab renders live and
 * history as separate sections, so picking the first card of each would expand
 * two, and picking the first of the rendered list would depend on which section
 * happened to be non-empty.
 */
export function newestExecutionId(executions: Execution[]): string | null {
  return nowProcessing(executions)[0]?.executionId ?? history(executions)[0]?.executionId ?? null;
}
