/**
 * Data Grid — shared 3-state sort cycle + server-mode sort translation.
 *
 * React Aria's Table toggles only ascending<->descending; we want a third state
 * that clears the sort and restores the original (unsorted) order. Both render
 * paths (RacTableBody, VirtualBody) call this so the behavior can't drift:
 *   unsorted -> ascending -> descending -> unsorted -> …
 */

import type { SortingState, Table } from '@tanstack/react-table';
import type { DataGridColumnMeta } from '../types';

export function cycleColumnSort<TRow>(table: Table<TRow>, columnId: string): void {
  const column = table.getColumn(columnId);
  if (!column?.getCanSort()) return;
  const current = column.getIsSorted();
  if (current === false) {
    column.toggleSorting(false); // unsorted -> ascending
  } else if (current === 'asc') {
    column.toggleSorting(true); // ascending -> descending
  } else {
    column.clearSorting(); // descending -> unsorted (original order)
  }
}

/**
 * Minimal structural shape `serverSortParams` needs from a column.
 *
 * Deliberately not `DataGridColumnDef<TRow>`: the helper only reads `id` + `meta`,
 * and a structural parameter lets one non-generic function serve grids over any
 * row type without the caller threading `TRow` through.
 */
export interface SortableColumnLike {
  id?: string;
  meta?: DataGridColumnMeta;
}

/** A resolved server sort: what to ask the backend for. */
export interface ServerSortSelection<TField extends string = string> {
  /** The backend field name, from the column's `meta.sortField`. */
  field: TField;
  order: 'asc' | 'desc';
  /** Where empty values go, from the column's `meta.sortNulls`. Omitted when unset. */
  nulls?: 'first' | 'last';
  /**
   * The grid's declared stable secondary sort, resolved to a backend field.
   * Omitted when undeclared, when its column carries no `sortField`, or when it
   * would duplicate the primary field.
   */
  secondary?: { field: string; order: 'asc' | 'desc' };
}

/**
 * Translate the grid's sort state into backend query params.
 *
 * Replaces the per-feature `sortToParams` + `Record<columnId, field>` pair that
 * each server-mode grid used to hand-write (three near-identical copies, three
 * different map names, and one map that had drifted out of sync with its columns'
 * `enableSorting`). The mapping now lives on the column as `meta.sortField`, which
 * is also what `useDataGrid` reads to decide whether a column is sortable at all —
 * so the two can no longer disagree.
 *
 * Returns `undefined` when there is no sort to apply (empty state, or the sorted
 * column declares no `sortField`). The CONSUMER owns the fallback, because "no
 * explicit sort" means different things per endpoint: some have a documented
 * default the API applies on its own, others require the param.
 *
 * Reads `sorting[0]` only. The grid is single-sort by construction —
 * `cycleColumnSort` calls `toggleSorting` without TanStack's `isMulti` flag, so a
 * header click always replaces rather than appends — and none of the list
 * endpoints accept a sort list. If multi-sort is ever wanted, this signature and
 * every endpoint behind it have to change together.
 *
 * `TField` narrows the returned `field` for endpoints whose param is a union
 * rather than a `string`. It is an assertion, not a check: back it up at the
 * declaration site with `sortField: 'name' satisfies ProviderModelSortField` in
 * the columns file, where a typo is caught.
 */
export function serverSortParams<TField extends string = string>(
  sorting: SortingState,
  columns: readonly SortableColumnLike[],
  options?: { secondarySort?: { columnId: string; desc?: boolean } }
): ServerSortSelection<TField> | undefined {
  const active = sorting[0];
  if (!active) return undefined;

  const field = findSortField(columns, active.id);
  if (!field) return undefined;

  const selection: ServerSortSelection<TField> = {
    field: field as TField,
    order: active.desc ? 'desc' : 'asc',
  };

  const nulls = findColumn(columns, active.id)?.meta?.sortNulls;
  if (nulls) selection.nulls = nulls;

  const secondary = options?.secondarySort;
  if (secondary) {
    const secondaryField = findSortField(columns, secondary.columnId);
    // Skip a secondary that IS the primary — it adds a redundant sort clause and
    // (on a cursor endpoint) an extra cursor component for no ordering benefit.
    if (secondaryField && secondaryField !== field) {
      selection.secondary = {
        field: secondaryField,
        order: secondary.desc === false ? 'asc' : 'desc',
      };
    }
  }

  return selection;
}

function findColumn(
  columns: readonly SortableColumnLike[],
  columnId: string
): SortableColumnLike | undefined {
  return columns.find((c) => c.id === columnId);
}

function findSortField(
  columns: readonly SortableColumnLike[],
  columnId: string
): string | undefined {
  return findColumn(columns, columnId)?.meta?.sortField;
}
