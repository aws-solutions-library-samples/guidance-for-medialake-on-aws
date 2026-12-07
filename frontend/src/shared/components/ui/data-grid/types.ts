/**
 * Data Grid — public types.
 *
 * The grid is split into: a `useDataGrid` controller (orchestration + state),
 * a `<DataGrid>` shell (rendering), and a consumer that owns data fetching.
 * This file is the contract between those layers.
 */

import type { ReactNode } from 'react';
import type {
  ColumnDef,
  ColumnFiltersState,
  ColumnOrderState,
  ExpandedState,
  HeaderGroup,
  Row,
  RowSelectionState,
  SortingState,
  Table,
  VisibilityState,
} from '@tanstack/react-table';

export type RowId = string;

/** Row density (P3) — drives padding via CSS vars. */
export type DataGridDensity = 'comfortable' | 'compact';

/** Runtime per-row state surfaced by `getRowState` (optimistic affordances; used fully in P3). */
export type RowRuntimeState = 'pending' | 'saving' | 'error';

/** Already-translated strings the grid renders for built-in controls (consumer calls `t()`). */
/** A bulk action operating on the current selection (rendered in the toolbar). */
export interface BulkAction {
  id: string;
  label: string;
  icon?: ReactNode;
  variant?: 'default' | 'danger';
  /**
   * Renders the action greyed out (and unpressable) — e.g. the caller lacks the
   * permission it needs. Disabled rather than hidden, so the control stays discoverable.
   */
  isDisabled?: boolean;
  /**
   * Most rows this action may act on at once. Defaults to the shared `MAX_BATCH_SIZE`
   * for DANGER actions (non-danger actions are uncapped unless they set one). Set it to
   * the endpoint's own bound when that differs — e.g. bulk asset delete accepts 500.
   */
  maxBatchSize?: number;
  onAction: (ids: RowId[]) => void | Promise<void>;
}

/** Per-column filter UI configuration (surfaced via column meta). */
export interface ColumnFilterConfig {
  /**
   * Only `multiselect` has a POPOVER UI (`FilterPopover`); a column declaring
   * `'text'`/`'select'` renders a trigger with nothing usable inside it.
   *
   * They are still valid, because the URL layer implements them: `createGridSearchSchema`
   * classifies every filter as `'multiselect' | 'scalar'` and round-trips scalars as
   * `?f_X=value`. So a consumer may use them WITH its own control plus `useGridUrlSync`
   * — it just cannot rely on the built-in popover yet.
   */
  type: 'text' | 'select' | 'multiselect';
  options?: Array<{ value: string; label: string }>;
}

/**
 * Server-data adapter (P2). The consumer wires a cursor/infinite query (e.g.
 * `useInfiniteListAdapter(useInfiniteList(...))`) and hands the result to the
 * grid. In server mode the grid does NOT sort/filter in-memory — it renders
 * `rows` as-is and reports sort changes via `onSortingChange` so the consumer
 * can refetch. There is no total count; pagination is cursor "load more".
 */
export interface ServerAdapter<TRow> {
  /** The rows fetched so far (flattened across pages). Must be a stable ref. */
  rows: TRow[];
  /** Initial load with no rows yet. */
  isLoading: boolean;
  /** A subsequent page (cursor) is being fetched. */
  isFetchingNextPage: boolean;
  /** Another page is available. */
  hasMore: boolean;
  /** Fetch the next cursor page. */
  fetchNextPage: () => void;
  /** The query is in an error state. */
  isError: boolean;
  /**
   * The failure itself. Declared here because `useInfiniteListAdapter` already
   * forwards React Query's error and the controller's `ServerPagination` already
   * promises it to `stateRenderers.error` — without it on the input type the value
   * had nowhere to enter from, so the documented capability was unreachable.
   */
  error?: unknown;
  /** Re-run the query (retry after an error). */
  refetch: () => void;
}

/** Cursor-pagination facade exposed on the controller in server mode. */
export interface ServerPagination {
  hasMore: boolean;
  isFetchingNextPage: boolean;
  isLoading: boolean;
  isError: boolean;
  /** The failure itself, so `stateRenderers.error` can say what went wrong. */
  error?: unknown;
  fetchNextPage: () => void;
  refetch: () => void;
}

/** Selection facade exposed by the controller (derived from TanStack selection state). */
export interface SelectionApi {
  selectedIds: RowId[];
  count: number;
  isAllSelected: boolean;
  isIndeterminate: boolean;
  /** O(1) membership test, so a row checkbox need not scan `selectedIds`. */
  has: (id: RowId) => boolean;
  toggleAll: () => void;
  clear: () => void;
}

export interface DataGridColumnMeta {
  /** Header + cell text alignment. */
  align?: 'left' | 'center' | 'right';
  /** Fixed/initial width (px number or CSS length). */
  width?: number | string;
  /** Accessible label for a column whose header is non-text (icon/actions column). */
  ariaLabel?: string;
  /** Per-column filter UI configuration (P1). */
  filter?: ColumnFilterConfig;
  /**
   * Backend sort field for this column, in SERVER mode.
   *
   * This is the single declaration of "can the backend sort by this column, and
   * under what name". `useDataGrid` defaults `enableSorting` from its presence
   * (server mode only), and `serverSortParams` reads it to build the query
   * params — so a column cannot offer a sort affordance the backend does not
   * support, and a supported field cannot be silently unreachable. Both used to
   * be possible when sortability lived in a separate `Record<columnId, field>`
   * map that had to be kept in sync with each column's `enableSorting` by hand
   * (that drift is how the executions grid ended up with `end_time` accepted by
   * the API and unreachable from the UI).
   *
   * Ignored in client mode, where TanStack sorts on the accessor.
   *
   * HOW TO MAKE A COLUMN UNSORTABLE — it depends on the mode, and the two are not
   * competing styles:
   *
   * * SERVER mode (a `server` adapter): omit `sortField`. Sortability is derived from
   *   it, so a column cannot offer a sort the backend will ignore. Do NOT also set
   *   `enableSorting: false` — it overrides the derivation and reintroduces the drift
   *   the derivation exists to prevent.
   * * CLIENT mode (a plain `data` array): set `enableSorting: false`. `sortField` is a
   *   backend field name and is ignored here, so it is not a lever.
   *
   * An explicit `enableSorting` always wins, which is the escape hatch for a
   * server-mode column that should sort in-memory.
   */
  sortField?: string;
  /**
   * Where rows with no value for this column sort, in server mode.
   *
   * Only meaningful on a nullable column. Without it the datastore decides, and
   * for an ascending sort that usually means nulls FIRST — so sorting the
   * executions list by "Ended" would surface every still-running run above every
   * completed one. Declare `'last'` on a column whose emptiness means
   * "not finished yet" so incomplete rows stay out of the way in both directions.
   */
  sortNulls?: 'first' | 'last';
}

// The value type is intentionally permissive; consumers supply typed accessors/cells.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type DataGridColumnDef<TRow> = ColumnDef<TRow, any> & { meta?: DataGridColumnMeta };

export interface DataGridFeatures {
  /** Column sorting (client-side in P0). Default true. */
  sorting?: boolean;
  /** Row selection (P1). Default false. */
  selection?: boolean | 'single' | 'multiple';
  /** Global (search) filter across rows (P1). Default false. */
  globalFilter?: boolean;
  /** Per-column filters (P1). Default false. */
  columnFilters?: boolean;
  /**
   * Drag-to-reorder columns in the column manager (P1). Default false.
   *
   * Implies {@link DataGridFeatures.columnVisibility} — reordering is only reachable
   * through the same panel.
   */
  reordering?: boolean;
  /**
   * Show/hide columns via the column manager. Default false.
   *
   * Separate from `reordering` because the two are independent wants and coupling
   * them blocked adoption: a page that just needed to tuck a noisy column away had to
   * accept drag-reordering to get the panel at all.
   */
  columnVisibility?: boolean;
  /** Expandable rows with an inline detail panel (P2). Default false. */
  expansion?: boolean;
  /**
   * In SERVER mode, still sort and filter in memory over the rows fetched so far.
   * Default false. Ignored in client mode, where in-memory shaping is the only kind.
   *
   * WHY THIS IS OPT-IN AND NOT THE DEFAULT
   * --------------------------------------
   * Server mode's normal contract is that the backend has already ordered and filtered the
   * result, so re-sorting in the browser would reorder a window the backend chose and then
   * present it as the whole answer. That remains the right default for any list the backend
   * can sort on demand.
   *
   * WHY IT EXISTS
   * -------------
   * Some lists can only be paged by cursor, yet the reader still needs to find a row within
   * what has loaded. An invocation list is the case in point: it pages by cursor because
   * time-ordered history has no stable offset, and its entire purpose is answering what
   * happened to one particular run. Without this flag such a grid had to choose between
   * paging (server mode, no search) and searching (client mode, one page only) — and the
   * second loses rows silently, which is how these grids came to be capped at one page.
   *
   * THE CAVEAT A CALLER ACCEPTS
   * ---------------------------
   * Shaping applies ONLY to loaded rows. A filter matching nothing on screen does not mean
   * nothing matches: it means nothing loaded so far matches, and a later page may. A surface
   * using this should say so rather than presenting an empty filter result as definitive.
   */
  clientShaping?: boolean;
}

export interface DataGridViewState {
  sorting: SortingState;
  columnVisibility: VisibilityState;
  globalFilter: string;
  columnFilters: ColumnFiltersState;
  columnOrder: ColumnOrderState;
  rowSelection: RowSelectionState;
  expanded: ExpandedState;
  density: DataGridDensity;
}

export interface RowAction<TRow> {
  id: string;
  /** Already-translated label (the consumer calls `t()`). */
  label: string;
  icon?: ReactNode;
  onAction: (row: TRow) => void;
  variant?: 'default' | 'danger';
  isHidden?: (row: TRow) => boolean;
  isDisabled?: (row: TRow) => boolean;
}

export interface DataGridStateRenderers {
  empty?: ReactNode;
  loading?: ReactNode;
  /**
   * Initial-load failure. Falls back to the built-in `DataGridError`, which offers a
   * retry when the server facade exposes one.
   *
   * Its absence is why nine surfaces hand-rolled their own error markup and returned
   * early instead of letting the grid render it — the option simply did not exist, so
   * "the grid has no error renderer" became a comment in several of them.
   *
   * A FUNCTION, not a node, so the renderer can offer a retry and report the cause;
   * `empty`/`loading` stay nodes because neither has anything to say about why.
   */
  error?: (context: { error: unknown; retry?: () => void }) => ReactNode;
}

export interface DataGridOptions<TRow> {
  /** Stable, human-chosen id for persistence/URL keys (P2+). Not a `useId()`. */
  gridId: string;
  /** REQUIRED stable ref (module const or `useMemo`) — a new ref recreates the table instance. */
  columns: DataGridColumnDef<TRow>[];
  /** REQUIRED — identity for row keys, selection, and optimistic swaps. */
  getRowId: (row: TRow) => RowId;
  /** Client mode: the full in-memory dataset. Omit when `server` is supplied. */
  data?: TRow[];
  /** Server mode (P2): cursor/infinite adapter. Exactly one of `data` | `server`. */
  server?: ServerAdapter<TRow>;
  /**
   * Notified whenever the sort state changes. In server mode the consumer
   * translates this into `{sortBy, sortOrder}` and refetches. Must be stable
   * (memoized) to preserve the controller's referential stability.
   */
  onSortingChange?: (sorting: SortingState) => void;
  features?: DataGridFeatures;
  rowActions?: RowAction<TRow>[];
  /** How rowActions render in the actions column. Default `'inline'`. */
  rowActionsVariant?: 'inline' | 'menu';
  getRowState?: (row: TRow) => RowRuntimeState | undefined;
  stateRenderers?: DataGridStateRenderers;
  /** Loading flag (consumer-owned fetch state). */
  isLoading?: boolean;
  /**
   * Failure from a consumer-owned fetch (client mode). Server mode reports its own via
   * the `server` facade, so this is for grids fed a plain `data` array.
   *
   * Without it a failed client-mode fetch could only arrive as an empty array, so the
   * grid said "No results" for an outage — which is why those pages returned early
   * with bespoke error markup instead.
   */
  error?: unknown;
  /** Retry for a consumer-owned fetch. Server mode falls back to `server.refetch`. */
  onRetry?: () => void;
  /** Accessible label for the grid (required for a11y). */
  'aria-label': string;
  initialSorting?: SortingState;
  /** Bulk actions operating on the current selection (P1). */
  bulkActions?: BulkAction[];
  /** Invoked when a row is activated (click/Enter). */
  onRowClick?: (row: TRow) => void;
  /** Already-translated strings for built-in controls. */
  /** Initial column order (P1). */
  initialColumnOrder?: ColumnOrderState;
  /**
   * Initial column visibility (P1). Map of columnId → visible. Columns absent
   * from the map default to visible; set `{ colId: false }` to hide a column by
   * default (still user-toggleable via the column manager). Overridden by
   * persisted state when `persistViewState` is on.
   */
  initialColumnVisibility?: VisibilityState;
  /** Initial column filters (P2 — e.g. seeded from the URL via `createGridSearchSchema`). */
  initialColumnFilters?: ColumnFiltersState;
  /**
   * Render via the virtualized body once the (fetched) row count exceeds this
   * number (P2). Unset → never virtualize. Server lists set a low value; small
   * client tables omit it.
   */
  virtualizationThreshold?: number;
  /**
   * Starting height estimate per row, in px, for the virtualizer. Rows are measured
   * once rendered, so this only governs unrendered ones — but that is precisely the
   * scrollbar's proportions on a long list. The shared default assumes single-line
   * cells; a grid whose rows wrap should declare its measured height, otherwise the
   * error compounds per unrendered row and the scrollbar jumps as they measure.
   */
  rowEstimate?: number;
  /**
   * Auto-fetch the next cursor page as the user nears the end of the list, so a
   * long list scrolls continuously instead of stopping at a "Load more" press
   * (server mode only; ignored in client mode).
   *
   * The visible button is replaced by a focusable-but-hidden fallback rather
   * than removed: auto-loading is driven by scroll position, and a keyboard-only
   * user who never scrolls the body still needs a way to advance the list.
   */
  infiniteScroll?: boolean;
  /**
   * Persist the durable per-user chrome (column order/visibility + density) to
   * localStorage keyed by `gridId`, surviving reload (P3). Sort + column filters
   * stay URL-owned (see `createGridSearchSchema`); selection stays ephemeral.
   */
  persistViewState?: boolean;
  /**
   * Row density for this grid. Defaults to `'compact'` (dense).
   *
   * Set `'comfortable'` only when a grid's rows genuinely need the room. There is
   * no runtime toggle and density is not persisted: it is a per-grid decision in
   * code, not a per-user preference, so this is the single place it is chosen.
   *
   * A grid that sets this and also passes an explicit `rowEstimate` must measure
   * that estimate at the density it actually renders — the virtual body's own
   * fallback already follows density, but an override does not.
   */
  initialDensity?: DataGridDensity;
  /**
   * Inline detail panel rendered under a row when expanded (P2). Requires
   * `features.expansion`. Receives the row's data. The grid keys the synthetic
   * detail row as `${getRowId(row)}::dg-detail`, so `getRowId` must not return
   * ids ending in `::dg-detail` (a trivial constraint for real id schemes).
   */
  renderExpandedRow?: (row: TRow) => ReactNode;
  /**
   * Whether a given row can expand (P2). Defaults to all rows when
   * `features.expansion` is on. Receives the row's data (not the TanStack row).
   */
  getRowCanExpand?: (row: TRow) => boolean;
}

export interface DataGridController<TRow> {
  table: Table<TRow>;
  rows: Row<TRow>[];
  /**
   * The visible header group. Renderers MUST read this instead of calling
   * `table.getHeaderGroups()` themselves: that call derives only from the
   * stable `table` ref, so the React Compiler memoizes it on first render and
   * the rendered column set can never follow a visibility/order change.
   */
  headerGroup: HeaderGroup<TRow> | undefined;
  state: DataGridViewState;
  features: DataGridFeatures & { sorting: boolean };
  isLoading: boolean;
  isEmpty: boolean;
  ariaLabel: string;
  /** True when the shell should render the virtualized body (`rows > threshold`). */
  virtualized: boolean;
  /** True when the grid auto-fetches the next page on scroll (server mode). */
  infiniteScroll: boolean;
  /** Consumer-declared starting row height for the virtualizer, in px. */
  rowEstimate?: number;
  /** Cursor-pagination facade — present only in server mode. */
  server?: ServerPagination;
  rowActions?: RowAction<TRow>[];
  rowActionsVariant: 'inline' | 'menu';
  getRowState?: (row: TRow) => RowRuntimeState | undefined;
  stateRenderers?: DataGridStateRenderers;
  /** Consumer-owned fetch failure (client mode). */
  error?: unknown;
  /** Consumer-owned retry (client mode). */
  onRetry?: () => void;
  selection: SelectionApi;
  bulkActions?: BulkAction[];
  onRowClick?: (row: TRow) => void;
  /** Inline detail-panel renderer (present only when `features.expansion`). */
  renderExpandedRow?: (row: TRow) => ReactNode;
  /** Current row density (P3). */
  density: DataGridDensity;
  actions: {
    setGlobalFilter: (value: string) => void;
    setColumnFilter: (columnId: string, value: unknown) => void;
    clearFilters: () => void;
    reorderColumns: (order: ColumnOrderState) => void;
    resetColumns: () => void;
    /** Show/hide a single column by id (column manager visibility toggles). */
    setColumnVisibility: (columnId: string, visible: boolean) => void;
    /** Flip a single column's visibility. */
    toggleColumnVisibility: (columnId: string) => void;
  };
  toolbar: {
    hasSearch: boolean;
    hasFilters: boolean;
    hasColumnManager: boolean;
  };
}
