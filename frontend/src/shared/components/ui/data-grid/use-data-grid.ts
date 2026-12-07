/**
 * Data Grid — controller hook.
 *
 * Owns the TanStack Table instance + view state and returns a single memoized
 * bundle consumed by `<DataGrid>`. Supports client mode + client sorting,
 * global/column filters, ephemeral row selection, and column ordering; server
 * mode and virtualization are later phases.
 *
 * Selection is EPHEMERAL: it is cleared whenever sorting or filters change, so
 * a selection never references rows the user can no longer see.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  getCoreRowModel,
  getExpandedRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnFiltersState,
  type ColumnOrderState,
  type ExpandedState,
  type RowSelectionState,
  type SortingState,
  type VisibilityState,
} from '@tanstack/react-table';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import type {
  DataGridColumnMeta,
  DataGridController,
  DataGridDensity,
  DataGridOptions,
  RowId,
  SelectionApi,
  ServerPagination,
} from './types';
import { loadViewState, saveViewState } from './state/view-state-persistence';

function columnIdOf<TRow>(column: DataGridOptions<TRow>['columns'][number]): string | null {
  if (column.id) return column.id;
  if ('accessorKey' in column && typeof column.accessorKey === 'string') return column.accessorKey;
  return null;
}

/** Keep non-hideable identity columns first and built-in Actions last when reordering. */
function normalizeLockedColumnOrder<TRow>(
  order: ColumnOrderState,
  columns: DataGridOptions<TRow>['columns']
): ColumnOrderState {
  if (order.length === 0) return order;

  const definitions = columns
    .map((column) => ({
      id: columnIdOf(column),
      locked: column.enableHiding === false,
    }))
    .filter((entry): entry is { id: string; locked: boolean } => Boolean(entry.id));
  const known = new Set(definitions.map((entry) => entry.id));
  const start = definitions
    .filter((entry) => entry.locked && entry.id !== '__actions')
    .map((entry) => entry.id);
  const end = definitions.filter((entry) => entry.id === '__actions').map((entry) => entry.id);
  const locked = new Set([...start, ...end]);
  const center = [
    ...order.filter((id) => known.has(id) && !locked.has(id)),
    ...definitions.map((entry) => entry.id).filter((id) => !locked.has(id) && !order.includes(id)),
  ];
  return [...start, ...center, ...end];
}

export function useDataGrid<TRow>(options: DataGridOptions<TRow>): DataGridController<TRow> {
  const {
    columns,
    getRowId,
    data,
    server,
    onSortingChange,
    features: featuresProp,
    rowActions,
    rowActionsVariant = 'inline',
    getRowState,
    stateRenderers,
    isLoading = false,
    error: consumerError,
    onRetry,
    initialSorting,
    initialColumnOrder,
    initialColumnVisibility,
    initialColumnFilters,
    virtualizationThreshold,
    rowEstimate,
    infiniteScroll = false,
    persistViewState = false,
    initialDensity,
    bulkActions,
    onRowClick,
    renderExpandedRow,
    getRowCanExpand,
    gridId,
  } = options;
  const ariaLabel = options['aria-label'];

  // Read persisted chrome (column order/visibility) once on mount.
  // Lazy initializer → runs once, adds no dependency to the controller memo.
  const [persisted] = useState(() => (persistViewState ? loadViewState(gridId, columns) : null));

  // Server mode renders the fetched rows as-is (no client sort/filter); client
  // mode owns the full in-memory dataset.
  const tableData = server ? server.rows : (data ?? []);

  const features = useMemo(
    () => ({
      sorting: true,
      selection: false as const,
      globalFilter: false,
      columnFilters: false,
      reordering: false,
      columnVisibility: false,
      ...featuresProp,
    }),
    [featuresProp]
  );

  const [sorting, setSorting] = useState<SortingState>(initialSorting ?? []);
  const [globalFilter, setGlobalFilterState] = useState('');
  const [columnFilters, setColumnFilters] = useState<ColumnFiltersState>(
    initialColumnFilters ?? []
  );
  const [columnOrder, setColumnOrder] = useState<ColumnOrderState>(() => {
    const stored = persisted?.columnOrder ?? initialColumnOrder ?? [];
    return normalizeLockedColumnOrder(stored, columns);
  });
  // Controlled (was uncontrolled / read from the table) so it can be persisted.
  //
  // MERGED, not replaced: the consumer's initial map seeds the defaults and the
  // user's persisted choices override them per column. `persisted ?? initial`
  // could not survive a grid GAINING a column — `migrateViewState` drops unknown
  // ids on load, so a returning user's blob simply has no entry for the new
  // column, and under `??` the whole initial map was discarded with it. The new
  // column then shipped visible to everyone who had ever opened that grid and
  // hidden to everyone who had not. Spreading keeps `hidden-by-default` working
  // for new columns while still honouring every column the user has toggled.
  const [columnVisibility, setColumnVisibility] = useState<VisibilityState>(() => ({
    ...(initialColumnVisibility ?? {}),
    ...(persisted?.columnVisibility ?? {}),
  }));
  // Dense by default. A grid may declare `initialDensity` when its rows genuinely
  // need the extra room, but there is no runtime toggle: density is a per-grid
  // decision in code, not a per-user preference, so it is neither persisted nor
  // exposed as a control. `rowEstimate` in the virtual body derives its default
  // from this, so the fallback estimate follows automatically.
  const density: DataGridDensity = initialDensity ?? 'compact';
  const [rowSelection, setRowSelection] = useState<RowSelectionState>({});
  const [expanded, setExpanded] = useState<ExpandedState>({});

  const clearSelection = useCallback(() => setRowSelection({}), []);

  const setGlobalFilter = useCallback(
    (v: string) => {
      setGlobalFilterState(v);
      clearSelection();
    },
    [clearSelection]
  );

  const setColumnFilter = useCallback(
    (id: string, value: unknown) => {
      setColumnFilters((prev) => {
        const next = prev.filter((f) => f.id !== id);
        if (value != null && !(Array.isArray(value) && value.length === 0) && value !== '') {
          next.push({ id, value });
        }
        return next;
      });
      clearSelection();
    },
    [clearSelection]
  );

  const clearFilters = useCallback(() => {
    setColumnFilters([]);
    setGlobalFilterState('');
    clearSelection();
  }, [clearSelection]);

  // Keep a live ref so the sort handler can resolve functional updaters without
  // depending on `sorting` (which would churn the callback identity every sort).
  const sortingRef = useRef(sorting);
  sortingRef.current = sorting;

  const onSortingChangeWrapped = useCallback(
    (updater: SortingState | ((s: SortingState) => SortingState)) => {
      const next = typeof updater === 'function' ? updater(sortingRef.current) : updater;
      setSorting(next);
      clearSelection();
      // In server mode the consumer refetches with the new sort; in client mode
      // this is a harmless observability hook (e.g. URL sync in a later slice).
      onSortingChange?.(next);
    },
    [clearSelection, onSortingChange]
  );

  // Route the table's own change handlers through the selection-clearing path too,
  // so the ephemeral-selection invariant holds regardless of how filters change
  // (the actions.* wrappers and the TanStack table API are both covered).
  const onColumnFiltersChangeWrapped = useCallback(
    (updater: ColumnFiltersState | ((s: ColumnFiltersState) => ColumnFiltersState)) => {
      setColumnFilters(updater);
      clearSelection();
    },
    [clearSelection]
  );
  const onGlobalFilterChangeWrapped = useCallback(
    (updater: string | ((s: string) => string)) => {
      setGlobalFilterState(updater);
      clearSelection();
    },
    [clearSelection]
  );

  const usesFilter = features.globalFilter || features.columnFilters;

  // Server mode: a column is sortable iff it declares the backend field to sort
  // on (`meta.sortField`). Deriving it here means sortability has ONE declaration
  // site — a column cannot render a sort affordance the backend will ignore, and
  // a field the backend supports cannot be silently unreachable because someone
  // updated a lookup map and forgot the matching `enableSorting`.
  //
  // An explicit `enableSorting` on the column still wins, so a consumer can force
  // a column off (or opt a client-sorted column in) without fighting the default.
  //
  // Depends on the PRIMITIVE `isServerMode`, never the `server` object: a consumer
  // that hands us a non-memoized adapter would otherwise produce a new columns
  // array every render, recreating the whole table instance.
  const isServerMode = Boolean(server);
  // Whether shaping happens in the browser. In server mode that is opt-in
  // (`features.clientShaping`) because the backend normally owns order and filtering; see
  // the flag's own docs for the trade it accepts.
  const shapeInMemory = !isServerMode || Boolean(features.clientShaping);
  const serverColumns = useMemo(() => {
    // With in-memory shaping the backend field is irrelevant to sortability: the browser
    // does the sorting, so deriving `enableSorting` from `sortField` would silently
    // disable every column that has no backend sort — which is all of them on a list the
    // backend cannot sort.
    if (!isServerMode || shapeInMemory) return columns;
    return columns.map((col) =>
      col.enableSorting === undefined
        ? {
            ...col,
            enableSorting: Boolean((col.meta as DataGridColumnMeta | undefined)?.sortField),
          }
        : col
    );
  }, [columns, isServerMode, shapeInMemory]);

  const onColumnOrderChangeWrapped = useCallback(
    (updater: ColumnOrderState | ((current: ColumnOrderState) => ColumnOrderState)) => {
      setColumnOrder((current) =>
        normalizeLockedColumnOrder(
          typeof updater === 'function' ? updater(current) : updater,
          columns
        )
      );
    },
    [columns]
  );

  const table = useReactTable<TRow>({
    data: tableData,
    columns: serverColumns,
    getRowId,
    getCoreRowModel: getCoreRowModel(),
    // Server mode: rows arrive pre-sorted/-filtered, so shaping is the backend's job
    // UNLESS the caller opted into shaping what has loaded.
    ...(isServerMode && !shapeInMemory && { manualSorting: true, manualFiltering: true }),
    ...(features.sorting && {
      ...(shapeInMemory && { getSortedRowModel: getSortedRowModel() }),
      onSortingChange: onSortingChangeWrapped,
    }),
    ...(usesFilter && {
      getFilteredRowModel: getFilteredRowModel(),
      onColumnFiltersChange: onColumnFiltersChangeWrapped,
      onGlobalFilterChange: onGlobalFilterChangeWrapped,
    }),
    ...(features.selection && {
      enableRowSelection: true,
      // `'single'` was advertised by the type and never implemented: only truthiness
      // was checked, so a grid asking for single-select got multi-select AND a
      // select-all header checkbox. TanStack enforces the cap for us.
      ...(features.selection === 'single' && { enableMultiRowSelection: false }),
      onRowSelectionChange: setRowSelection,
    }),
    ...(features.reordering && { onColumnOrderChange: onColumnOrderChangeWrapped }),
    onColumnVisibilityChange: setColumnVisibility,
    ...(features.expansion && {
      getExpandedRowModel: getExpandedRowModel(),
      onExpandedChange: setExpanded,
      // Without sub-rows, a row can only expand if this predicate allows it.
      getRowCanExpand: getRowCanExpand ? (row) => getRowCanExpand(row.original) : () => true,
    }),
    state: {
      ...(features.sorting && { sorting }),
      ...(usesFilter && { columnFilters, globalFilter }),
      ...(features.selection && { rowSelection }),
      ...(features.reordering && { columnOrder }),
      ...(features.expansion && { expanded }),
      columnVisibility,
    },
  });

  const rows = table.getRowModel().rows;

  const selection: SelectionApi = useMemo(() => {
    const selectedIds = Object.keys(rowSelection).filter((k) => rowSelection[k]) as RowId[];
    const total = rows.length;
    return {
      selectedIds,
      count: selectedIds.length,
      has: (id: RowId) => rowSelection[id] === true,
      isAllSelected: total > 0 && selectedIds.length === total,
      isIndeterminate: selectedIds.length > 0 && selectedIds.length < total,
      toggleAll: () => table.toggleAllRowsSelected(),
      clear: clearSelection,
    };
  }, [rowSelection, rows.length, table, clearSelection]);

  // Captured once so `actions` stays identity-stable: consumers pass these as inline
  // object literals (`initialColumnVisibility: { executionId: false }`), so reading
  // them directly in the memo below would give it a new identity every render and
  // recreate the table instance.
  const [initialChrome] = useState(() => ({
    columnOrder: normalizeLockedColumnOrder(initialColumnOrder ?? [], columns),
    columnVisibility: initialColumnVisibility ?? {},
  }));

  const actions = useMemo(
    () => ({
      setGlobalFilter,
      setColumnFilter,
      clearFilters,
      reorderColumns: onColumnOrderChangeWrapped,
      // Restores the CONSUMER's declared defaults, not a blank slate: a column that
      // ships hidden (e.g. an id column behind the column manager) must go back to
      // hidden, not become visible. Resetting visibility at all is the fix — this
      // only reset the ORDER, so the button did nothing at all for the far more
      // common case of "I hid some columns and want them back".
      resetColumns: () => {
        setColumnOrder(initialChrome.columnOrder);
        setColumnVisibility(initialChrome.columnVisibility);
      },
      setColumnVisibility: (id: string, visible: boolean) =>
        setColumnVisibility((prev) => ({ ...prev, [id]: visible })),
      toggleColumnVisibility: (id: string) =>
        setColumnVisibility((prev) => ({ ...prev, [id]: prev[id] === false })),
    }),
    [setGlobalFilter, setColumnFilter, clearFilters, initialChrome, onColumnOrderChangeWrapped]
  );

  // Persist the durable chrome subset (debounced). Lives OUTSIDE the controller
  // memo, so the controller stability invariant is untouched.
  const persistKey = persistViewState ? JSON.stringify({ columnOrder, columnVisibility }) : '';
  const debouncedPersistKey = useDebouncedValue(persistKey, 300);
  const persistMounted = useRef(false);
  useEffect(() => {
    if (!persistViewState) return;
    // Skip the first run — state was just seeded FROM storage; don't echo it back.
    if (!persistMounted.current) {
      persistMounted.current = true;
      return;
    }
    saveViewState(gridId, JSON.parse(debouncedPersistKey));
  }, [debouncedPersistKey, persistViewState, gridId]);

  const toolbar = useMemo(
    () => ({
      hasSearch: !!features.globalFilter,
      hasFilters: !!features.columnFilters,
      // Either want opens the panel; `reordering` implies visibility because the
      // panel is the only place to drag from.
      hasColumnManager: !!(features.reordering || features.columnVisibility),
    }),
    [features.globalFilter, features.columnFilters, features.reordering, features.columnVisibility]
  );

  // Build the server facade from PRIMITIVE adapter fields (never the `server`
  // object identity) so the controller bundle stays stable even if a
  // consumer hands us a non-memoized adapter.
  const serverFacade = useMemo<ServerPagination | undefined>(
    () =>
      server
        ? {
            hasMore: server.hasMore,
            isFetchingNextPage: server.isFetchingNextPage,
            isLoading: server.isLoading,
            isError: server.isError,
            // Carried through rather than dropped: `ServerPagination.error` is
            // documented as what `stateRenderers.error` reports, and the adapter
            // supplies it, but the facade used to omit it — so an error renderer
            // could only ever say that something failed, never what.
            error: server.error,
            fetchNextPage: server.fetchNextPage,
            refetch: server.refetch,
          }
        : undefined,
    // Intentionally depend on the adapter's PRIMITIVE fields, not the `server`
    // object — a churning adapter identity must not invalidate the bundle.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      server?.error,
      server?.hasMore,
      server?.isFetchingNextPage,
      server?.isLoading,
      server?.isError,
      server?.fetchNextPage,
      server?.refetch,
    ]
  );

  // Loading/empty are computed inside the bundle from the memoized facade +
  // primitive `isLoading`, so the bundle never depends on the raw adapter's
  // object identity.
  return useMemo<DataGridController<TRow>>(() => {
    const effectiveIsLoading = serverFacade ? serverFacade.isLoading : isLoading;
    return {
      table,
      rows,
      // The VISIBLE header group, resolved here rather than in the renderers.
      // `table.getHeaderGroups()` derives only from the stable `table` ref, so
      // a renderer that calls it directly gets it memoized on first render by
      // the React Compiler and then never sees a column visibility/order
      // change — the same hazard already documented for `rows` and
      // `sortDescriptor`. That froze the rendered column set: toggling a
      // column in the column manager flipped the checkbox and the controller
      // state but never added or removed the column (found live on the
      // executions grid's Execution ID column). Computed inside this memo, it
      // is recomputed whenever `columnVisibility` / `columnOrder` change
      // because both are dependencies of the memo.
      headerGroup: table.getHeaderGroups()[0],
      state: {
        sorting,
        columnVisibility,
        globalFilter,
        columnFilters,
        columnOrder,
        rowSelection,
        expanded,
        density,
      },
      features,
      isLoading: effectiveIsLoading,
      isEmpty: !effectiveIsLoading && rows.length === 0,
      ariaLabel,
      virtualized: virtualizationThreshold != null && rows.length > virtualizationThreshold,
      // Auto-paging only means anything with a cursor source behind it.
      infiniteScroll: Boolean(infiniteScroll && serverFacade),
      rowEstimate,
      server: serverFacade,
      rowActions,
      rowActionsVariant,
      getRowState,
      stateRenderers,
      error: consumerError,
      onRetry,
      selection,
      bulkActions,
      onRowClick,
      renderExpandedRow: features.expansion ? renderExpandedRow : undefined,
      density,
      actions,
      toolbar,
    };
  }, [
    table,
    rows,
    // The column set. `table` is referentially STABLE across renders, so a
    // consumer that rebuilds `columns` — the normal way to fold in data that
    // arrives later, e.g. a bulk "is an update available" answer keyed per row —
    // changed nothing in this list and the controller was reused. The body then
    // kept rendering the cell closures built on the FIRST render, which had
    // captured the not-yet-loaded values, so those columns stayed permanently
    // empty while the network call had plainly succeeded. Same hazard as the
    // `consumerError`/`onRetry` omission noted below, and the reason the grid must
    // depend on the columns it was handed.
    serverColumns,
    // In server/manual mode TanStack's `getRowModel()` can return a
    // referentially-stable `rows` array across a data change (a live refetch
    // that swaps row content under stable ids), which would leave this
    // controller — and therefore the grid's context consumers — from
    // re-rendering. Depend on the source data identity too so a live update
    // always produces a fresh controller.
    tableData,
    sorting,
    columnVisibility,
    globalFilter,
    columnFilters,
    columnOrder,
    rowSelection,
    expanded,
    features,
    isLoading,
    ariaLabel,
    virtualizationThreshold,
    rowEstimate,
    infiniteScroll,
    serverFacade,
    rowActions,
    rowActionsVariant,
    getRowState,
    stateRenderers,
    // Both are READ in the bundle above. Omitting them meant a client-mode grid
    // whose fetch failed could keep serving the previous controller — the error
    // arrives while `rows` is still `[]` and `isLoading` is already false, so
    // nothing else in this list changes and `stateRenderers.error` never renders.
    consumerError,
    onRetry,
    selection,
    bulkActions,
    onRowClick,
    renderExpandedRow,
    density,
    actions,
    toolbar,
  ]);
}
