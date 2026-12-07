/**
 * Data Grid — view-state persistence.
 *
 * Persists the durable per-user CHROME subset to localStorage keyed by `gridId`:
 * `{ schemaVersion, columnOrder, columnVisibility }`. Sort + column filters are
 * deliberately NOT persisted here — they are URL-owned (shareable) via
 * `createGridSearchSchema`; selection/expansion/search stay ephemeral.
 *
 * Density is NOT persisted. It stopped being a user choice when the toggle was
 * removed (grids are dense by default and may declare `initialDensity`), and a
 * persisted value would then be unreachable: anyone whose stored blob said
 * `comfortable` would be pinned to it forever with no control to change it back.
 * `VIEW_STATE_VERSION` was bumped to 2 for exactly that reason — the migrator
 * clears on a version mismatch, so those stale blobs are discarded on load.
 *
 * `migrateViewState` is a PURE clear-on-load migrator: on a stale/missing
 * `schemaVersion` it discards (returns null), and it drops any persisted column
 * ids that no longer exist in the current column set.
 */

import type { ColumnOrderState, VisibilityState } from '@tanstack/react-table';
import { logger } from '@/utils/logger';
import type { DataGridColumnDef } from '../types';

/**
 * 2 — density dropped from the persisted shape.
 *
 * Bumping this is load-bearing rather than bookkeeping: it invalidates v1 blobs
 * that recorded a density the user can no longer change.
 */
export const VIEW_STATE_VERSION = 2;

const keyFor = (gridId: string) => `mlake-grid-view:${gridId}`;

export interface PersistedViewState {
  schemaVersion: number;
  columnOrder: ColumnOrderState;
  columnVisibility: VisibilityState;
}

export type ViewStateSubset = Omit<PersistedViewState, 'schemaVersion'>;

function columnIds<TRow>(columns: DataGridColumnDef<TRow>[]): Set<string> {
  const ids = new Set<string>();
  for (const c of columns) {
    const id = c.id ?? ('accessorKey' in c ? String(c.accessorKey) : undefined);
    if (id) ids.add(id);
  }
  return ids;
}

/**
 * Pure: validate the persisted blob against the current version + columns.
 * Returns the usable subset, or null to clear-on-load (stale/garbage).
 */
export function migrateViewState<TRow>(
  persisted: unknown,
  currentVersion: number,
  currentColumns: DataGridColumnDef<TRow>[]
): ViewStateSubset | null {
  if (
    !persisted ||
    typeof persisted !== 'object' ||
    (persisted as PersistedViewState).schemaVersion !== currentVersion
  ) {
    if (persisted != null) {
      logger.warn('[DataGrid] Discarding stale/invalid persisted view state', {
        version: (persisted as PersistedViewState)?.schemaVersion,
        currentVersion,
      });
    }
    return null;
  }

  const ids = columnIds(currentColumns);
  const p = persisted as PersistedViewState;
  // Defensive: a versioned-but-malformed blob (non-array order, non-object /
  // non-boolean visibility) must not throw or restore garbage.
  const columnOrder = (Array.isArray(p.columnOrder) ? p.columnOrder : []).filter((id) =>
    ids.has(id)
  );
  const rawVisibility =
    p.columnVisibility && typeof p.columnVisibility === 'object' ? p.columnVisibility : {};
  const columnVisibility = Object.fromEntries(
    Object.entries(rawVisibility).filter(([id, v]) => ids.has(id) && typeof v === 'boolean')
  );
  return { columnOrder, columnVisibility };
}

export function loadViewState<TRow>(
  gridId: string,
  columns: DataGridColumnDef<TRow>[]
): ViewStateSubset | null {
  try {
    const raw = localStorage.getItem(keyFor(gridId));
    return migrateViewState(raw ? JSON.parse(raw) : null, VIEW_STATE_VERSION, columns);
  } catch {
    logger.warn('[DataGrid] Failed to read persisted view state', { gridId });
    return null;
  }
}

export function saveViewState(gridId: string, state: ViewStateSubset): void {
  try {
    localStorage.setItem(
      keyFor(gridId),
      JSON.stringify({ schemaVersion: VIEW_STATE_VERSION, ...state })
    );
  } catch {
    logger.warn('[DataGrid] Failed to persist view state', { gridId });
  }
}
