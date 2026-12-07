/**
 * Data Grid — presentational shell.
 *
 * Consumes a controller (from `useDataGrid`) via a memoized context and renders
 * the appropriate body / state. P0 renders the RAC Table path; virtualized and
 * card bodies arrive in later phases.
 */

import { lazy, Suspense, useMemo } from 'react';
import { DataGridContext } from '../context';
import type { DataGridController } from '../types';
import { AutoLoadSentinel } from './AutoLoadSentinel';
import { BulkActionBar } from './BulkActionBar';
import { LoadMore } from './LoadMore';
import { RacTableBody } from './RacTableBody';
import { Toolbar } from './Toolbar';
import { DataGridEmpty, DataGridError, DataGridLoading } from './states';

// Lazy so the virtualization (+ its deps) stay out of the small-table bundle path.
const VirtualBody = lazy(() => import('./VirtualBody').then((m) => ({ default: m.VirtualBody })));

interface DataGridProps<TRow> {
  controller: DataGridController<TRow>;
  /**
   * Consumer-owned header content — filter controls, an own search input, applied
   * chips — rendered in the toolbar's start region, left of the grid's own density
   * and column-manager buttons.
   *
   * A PROP rather than a `useDataGrid` option on purpose: the options object feeds
   * the controller memo, so a JSX element there would be a new identity every render
   * and would recreate the whole table instance.
   */
  toolbar?: React.ReactNode;
  /**
   * Set false when the page renders `<DataGridToolbar>` itself — e.g. above the card
   * that wraps the grid, so the header sits on the page background rather than
   * inheriting the card's. Without this the toolbar would render twice.
   */
  showToolbar?: boolean;
}

export function DataGrid<TRow>({ controller, toolbar, showToolbar = true }: DataGridProps<TRow>) {
  // controller is already memoized by useDataGrid; this keeps the provider value stable.
  const value = useMemo(() => controller, [controller]);

  // The failure, from either source: server mode reports through its facade, client
  // mode through the consumer's `error` option. Checked BEFORE `isEmpty` because a
  // failed fetch usually yields zero rows, and "No results" is the wrong story for an
  // outage — that mislabelling is what pushed pages into hand-rolling error markup.
  const failure = controller.server?.isError
    ? (controller.server.error ?? new Error('Request failed'))
    : controller.error;
  const retry = controller.onRetry ?? controller.server?.refetch;

  let body: React.ReactNode;
  if (controller.isLoading && controller.rows.length === 0) {
    body = controller.stateRenderers?.loading ?? <DataGridLoading />;
  } else if (failure != null && controller.rows.length === 0) {
    body = controller.stateRenderers?.error?.({ error: failure, retry }) ?? (
      <DataGridError onRetry={retry} />
    );
  } else if (controller.isEmpty) {
    body = controller.stateRenderers?.empty ?? <DataGridEmpty />;
  } else {
    body = (
      <>
        <BulkActionBar<TRow> />
        {controller.virtualized ? (
          <Suspense fallback={<DataGridLoading />}>
            <VirtualBody />
          </Suspense>
        ) : (
          <RacTableBody<TRow> />
        )}
        {/* Non-virtualized bodies scroll with the PAGE, so auto-loading rides an
            intersection marker here. The virtualized body owns its own scroller
            and triggers off its rendered range instead. */}
        {controller.infiniteScroll && !controller.virtualized && <AutoLoadSentinel<TRow> />}
        {controller.server && <LoadMore<TRow> />}
      </>
    );
  }

  return (
    <DataGridContext.Provider value={value}>
      {/* OUTSIDE the state branch on purpose. The toolbar now carries the controls
          that PRODUCE the empty state — a search box, the consumer's filters — so
          tearing it down when a filter matches nothing would strand the user with no
          way to widen the filter again. It also keeps the column manager reachable
          while a slow server page loads. */}
      {showToolbar && <Toolbar<TRow> slot={toolbar} />}
      {body}
    </DataGridContext.Provider>
  );
}
