/**
 * Data Grid — toolbar shell.
 *
 * The grid's header row. Two regions:
 *
 * * `dg-toolbar-start` — the grid's own global search box, plus whatever the
 *   consumer passes as `<DataGrid toolbar={...}>`: its filter controls, its own
 *   search input, applied-filter chips. It GROWS.
 * * `dg-toolbar-end` — grid-owned chrome (the column manager), pinned right.
 *
 * The consumer slot exists because grid chrome and page chrome were previously
 * forced onto separate rows. A grid with `reordering` but no `globalFilter` — which
 * is exactly `pipelines.executions` — rendered a whole row whose only content was a
 * right-aligned "Columns" button, with dead space beside it, directly above the
 * column headers. Filters and the column manager both belong to "how this table is
 * being viewed", so they belong on one line.
 *
 * Returns `null` only when there is nothing at all to show, so grids that opt into
 * no toolbar features and pass no slot render exactly as before.
 */

import { useMemo, type ReactNode } from 'react';
import { DataGridContext, useDataGridContext } from '../context';
import type { DataGridController } from '../types';
import { ColumnManager } from './ColumnManager';
import { Search } from './Search';

interface ToolbarProps {
  /** Consumer-owned header content (filters, chips). Rendered in the start region. */
  slot?: ReactNode;
  /**
   * Short status text (a stale-connection warning, a degraded-mode notice) shown
   * above the grid's buttons at the top right.
   *
   * Positioned OUT OF FLOW on purpose: it appears and disappears on its own schedule
   * — a dropped socket, a retry — and anything that reflows the header when it does
   * would shift the filter row under the user's cursor mid-click.
   */
  status?: ReactNode;
}

export function Toolbar<TRow>({ slot, status }: ToolbarProps) {
  const { toolbar } = useDataGridContext<TRow>();

  const hasStart = toolbar.hasSearch || slot != null;
  const hasEnd = toolbar.hasColumnManager || status != null;

  // `hasFilters` is deliberately NOT part of this: nothing below renders from it,
  // so a grid with column filters but no search, slot, column manager or status
  // rendered an empty `dg-toolbar` row — visible chrome with nothing in it.
  if (!hasStart && !hasEnd) {
    return null;
  }

  return (
    <div className="dg-toolbar">
      {hasStart && (
        <div className="dg-toolbar-start">
          {toolbar.hasSearch && <Search<TRow> />}
          {slot}
        </div>
      )}
      {hasEnd && (
        <div className="dg-toolbar-end">
          {status && <div className="dg-toolbar-status">{status}</div>}
          {toolbar.hasColumnManager && <ColumnManager />}
        </div>
      )}
    </div>
  );
}

/**
 * The same toolbar, placed by the consumer instead of by `<DataGrid>`.
 *
 * `<DataGrid>` renders its toolbar INSIDE whatever surface the page wraps it in, so
 * on a page that wraps the grid in a card the header sits on the card's own
 * background and reads as part of the table. Filters are page chrome, not table
 * content — they were visually separate before they moved onto the grid's row, and
 * losing that separation made the card look like it started with a row of controls.
 *
 * Rendering this above the card instead keeps the one-row layout (filters and the
 * column manager on the same line) while putting the header back on the page
 * background. Pair it with `showToolbar={false}` on `<DataGrid>` so the toolbar is
 * not rendered twice.
 *
 * It provides its own context from the controller, so it does not need to be a
 * descendant of `<DataGrid>`.
 */
export function DataGridToolbar<TRow>({
  controller,
  children,
  status,
}: {
  controller: DataGridController<TRow>;
  children?: ReactNode;
  /** See {@link ToolbarProps.status}. */
  status?: ReactNode;
}) {
  // Already memoized by useDataGrid; this keeps the provider value stable.
  const value = useMemo(() => controller, [controller]);
  return (
    <DataGridContext.Provider value={value}>
      <Toolbar<TRow> slot={children} status={status} />
    </DataGridContext.Provider>
  );
}
