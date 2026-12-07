/**
 * Data Grid — virtualized render path (large / server lists).
 *
 * RAC's `Table` can't virtualize, so this is a hand-rolled `role="grid"` built on
 * `@tanstack/react-virtual` with `measureElement` dynamic heights. Columns align
 * via a shared CSS-grid template (`--dg-cols`). A11y is plain ARIA: `aria-rowcount`
 * is the FULL row count (not just the rendered window) and each row carries its
 * absolute `aria-rowindex`. ROW-level keyboard nav uses `aria-activedescendant`
 * (Arrow/Page/Home/End; Enter activates the row, Space toggles selection); the
 * pointer is dropped while its row is scrolled out of the rendered window and
 * re-clamped when the row set shrinks, so it never references an absent node.
 *
 * Reduced vs the full keyboard model (accepted for this slice): cell-level (Left/Right)
 * navigation, column-filter header popovers, and row
 * expansion (a dev warning fires if expansion is enabled while virtualized).
 */

import { useEffect, useId, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { ChevronDown, ChevronsUpDown, ChevronUp } from 'lucide-react';
import { flexRender } from '@tanstack/react-table';
import { useVirtualizer } from '@tanstack/react-virtual';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useDataGridContext } from '../context';
import { alignClass } from '../utils/column-helpers';
import { cycleColumnSort } from '../utils/sort';
import { useAutoLoad } from '../utils/use-auto-load';
import { RowActions } from './RowActions';
import { RowSelectCheckbox, SelectAllCheckbox } from './SelectionColumn';
import type { DataGridColumnMeta } from '../types';
import '../styles/data-grid.css';

const ACTIONS_COLUMN_ID = '__actions';
/**
 * Starting row-height estimates, in px, for rows of SINGLE-LINE TEXT.
 *
 * Derived from the CSS, not guessed: `.dg-virtual-td` is `padding: var(--dg-pad-y)`,
 * which is `0.75rem` (12px) comfortable and `0.375rem` (6px) compact, around a ~20px
 * line box, plus a 1px row border. 12+20+12 ≈ 44 and 6+20+6 ≈ 32.
 *
 * A grid whose cells are TALLER than one line of text — a status pill, a badge, a
 * two-line label — needs `rowEstimate` on the options instead of a change here, because
 * these numbers are correct for the plain case and only unrendered rows use them. The
 * executions grid overrides to 51 for exactly this reason (a 22px `StatusPill`), and
 * getting it wrong shows up as scrollbar drift that compounds per unrendered row.
 */
const ROW_ESTIMATE = 44;
const ROW_ESTIMATE_COMPACT = 32;
const OVERSCAN = 8;
const PAGE_STEP = 10;
/**
 * Fetch the next page once the rendered window is this close to the end.
 *
 * Larger than the overscan so the request starts while there is still content
 * left to scroll through.
 */
const PREFETCH_ROWS = 10;
const SELECT_TRACK = '2.75rem';

function columnWidth(meta: DataGridColumnMeta): string {
  if (typeof meta.width === 'number') return `${meta.width}px`;
  if (typeof meta.width === 'string') return meta.width;
  return 'minmax(0, 1fr)';
}

export function VirtualBody<TRow>() {
  const { t } = useI18n('data-grid');
  const grid = useDataGridContext<TRow>();
  const {
    table,
    rows,
    headerGroup,
    ariaLabel,
    features,
    rowActions,
    rowActionsVariant,
    getRowState,
    onRowClick,
    density,
  } = grid;

  const showSelect = Boolean(features.selection);
  // See RacTableBody: no select-all when the grid holds a single row.
  const allowsMultiSelect = features.selection !== 'single';
  const idBase = useId();
  const scrollRef = useRef<HTMLDivElement>(null);
  const [activeIndex, setActiveIndex] = useState(0);
  // The active row is a KEYBOARD cursor for `aria-activedescendant`, not a
  // selection, so it must only be visible while focus is inside the grid.
  // Painted unconditionally it made every table open with row 0 highlighted in
  // exactly the colour `:hover` uses, which reads as an automatic selection that
  // then never clears — clicking elsewhere on the page appeared to do nothing.
  //
  // Tracking focus rather than listening for outside clicks is enough for both
  // halves of that: `onBlur` is `focusout`, and clicking any non-focusable part
  // of the page moves focus to `<body>`, which fires it with a null
  // `relatedTarget`. Checkbox selection is deliberately NOT cleared here — the
  // bulk-action bar sits outside this container, so clearing on focus loss would
  // empty the selection before the action could be pressed.
  const [isFocused, setIsFocused] = useState(false);

  // Iterate the controller's `rows` (recomputed by useDataGrid on data change),
  // not `table.getRowModel()` — the opaque call on a stable `table` ref lets the
  // React Compiler memoize this body and miss live updates. See RacTableBody.
  // The header group comes from the controller for exactly the same reason:
  // derived from `table` alone it freezes, and the rendered column set stops
  // following column visibility/order changes.
  const headers = headerGroup?.headers ?? [];
  const colCount = headers.length + (showSelect ? 1 : 0);

  // Shared column template so header and rows align (CSS grid).
  const template = [
    ...(showSelect ? [SELECT_TRACK] : []),
    ...headers.map((h) => columnWidth((h.column.columnDef.meta ?? {}) as DataGridColumnMeta)),
  ].join(' ');

  // Compact density → shorter rows; keep the virtualizer's initial estimate close.
  // A consumer whose rows wrap can override, because the shared defaults assume
  // single-line cells and the error compounds across every unmeasured row.
  const rowEstimate =
    grid.rowEstimate ?? (density === 'compact' ? ROW_ESTIMATE_COMPACT : ROW_ESTIMATE);
  // Sort indicator comes from the CONTROLLER's state, never `column.getIsSorted()`.
  // `table` is a stable ref, so a value derived only from it can be memoized on first
  // render and never recompute under the React Compiler — the header then keeps
  // rendering `aria-sort="none"` and an inactive chevron while the grid is visibly
  // sorted. `RacTableBody` documents and fixes the same trap for `sortDescriptor`;
  // this body was still reading it off the column, so making a grid always-virtualized
  // reintroduced the bug on that surface. `state.sorting` is recomputed by
  // `useDataGrid` and listed in its controller memo's dependencies.
  const activeSort = grid.state.sorting?.[0];
  const sortDirectionFor = (columnId: string): 'asc' | 'desc' | false =>
    activeSort?.id === columnId ? (activeSort.desc ? 'desc' : 'asc') : false;

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => rowEstimate,
    overscan: OVERSCAN,
  });
  const virtualItems = virtualizer.getVirtualItems();

  // Auto-load (infinite scroll): fetch the next cursor page once the rendered
  // window reaches within PREFETCH_ROWS of the end, so the list grows ahead of
  // the scroll rather than stopping at the bottom. Driven off the virtualizer's
  // range because this body owns its own scroll container — an
  // IntersectionObserver marker placed after it would sit permanently in view.
  const maybeAutoLoad = useAutoLoad(grid.server, grid.infiniteScroll);
  const lastRenderedIndex = virtualItems.length ? virtualItems[virtualItems.length - 1].index : -1;
  useEffect(() => {
    if (lastRenderedIndex >= rows.length - PREFETCH_ROWS) maybeAutoLoad();
  }, [lastRenderedIndex, rows.length, maybeAutoLoad]);

  // Keep the active pointer inside the data, and only advertise it when the grid
  // holds focus AND its row is actually rendered — ARIA requires
  // aria-activedescendant to reference a live element, and virtualized rows
  // unmount as they scroll out of view.
  const safeActiveIndex = rows.length ? Math.min(activeIndex, rows.length - 1) : 0;
  const activeIsRendered = virtualItems.some((v) => v.index === safeActiveIndex);
  const showActiveRow = isFocused && rows.length > 0 && activeIsRendered;

  // Re-clamp when the row set shrinks below the active index (e.g. a sort/filter
  // refetch returns fewer rows) so the pointer never dangles past the end.
  useEffect(() => {
    if (activeIndex > rows.length - 1) setActiveIndex(Math.max(0, rows.length - 1));
  }, [rows.length, activeIndex]);

  // Expansion isn't supported in the virtualized body — warn once if requested.
  useEffect(() => {
    if (features.expansion) {
      logger.warn(
        '[VirtualBody] Row expansion is not supported in the virtualized body; rows will not expand.'
      );
    }
  }, [features.expansion]);

  const rowDomId = (index: number) => `${idBase}-row-${index}`;

  const moveActive = (next: number) => {
    const clamped = Math.max(0, Math.min(rows.length - 1, next));
    setActiveIndex(clamped);
    virtualizer.scrollToIndex(clamped, { align: 'auto' });
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault();
        moveActive(safeActiveIndex + 1);
        break;
      case 'ArrowUp':
        e.preventDefault();
        moveActive(safeActiveIndex - 1);
        break;
      case 'PageDown':
        e.preventDefault();
        moveActive(safeActiveIndex + PAGE_STEP);
        break;
      case 'PageUp':
        e.preventDefault();
        moveActive(safeActiveIndex - PAGE_STEP);
        break;
      case 'Home':
        e.preventDefault();
        moveActive(0);
        break;
      case 'End':
        e.preventDefault();
        moveActive(rows.length - 1);
        break;
      case 'Enter': {
        const row = rows[safeActiveIndex];
        if (row && onRowClick) {
          e.preventDefault();
          onRowClick(row.original);
        }
        break;
      }
      case ' ': {
        // Always prevent the container's default page-scroll on Space.
        e.preventDefault();
        const row = rows[safeActiveIndex];
        if (!row) break;
        // Space toggles selection when enabled; otherwise activates.
        if (features.selection) row.toggleSelected();
        else onRowClick?.(row.original);
        break;
      }
      default:
        break;
    }
  };

  return (
    <div
      ref={scrollRef}
      className="dg-virtual-scroll"
      data-density={density}
      role="grid"
      aria-label={ariaLabel}
      aria-rowcount={rows.length + 1}
      aria-colcount={colCount}
      tabIndex={0}
      aria-activedescendant={showActiveRow ? rowDomId(safeActiveIndex) : undefined}
      onKeyDown={onKeyDown}
      onFocus={() => setIsFocused(true)}
      onBlur={(e) => {
        // focusout bubbles, so ignore focus moving BETWEEN elements inside the grid
        // (a row checkbox to a kebab). A null relatedTarget means focus left for
        // <body> — i.e. a click on empty page chrome — and must clear.
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setIsFocused(false);
      }}
      style={{ ['--dg-cols' as string]: template } as CSSProperties}
    >
      {/* Sticky header */}
      <div className="dg-virtual-head" role="row" aria-rowindex={1}>
        {showSelect && (
          <div
            className="dg-virtual-th dg-select"
            role="columnheader"
            aria-colindex={1}
            aria-label={allowsMultiSelect ? undefined : t('SELECTION.COLUMN')}
          >
            {allowsMultiSelect ? (
              <SelectAllCheckbox selection={grid.selection} />
            ) : (
              <span aria-hidden="true" />
            )}
          </div>
        )}
        {headers.map((header, i) => {
          const column = header.column;
          const meta = (column.columnDef.meta ?? {}) as DataGridColumnMeta;
          const canSort = Boolean(features.sorting && column.getCanSort());
          const sorted = sortDirectionFor(column.id);
          return (
            <div
              key={header.id}
              role="columnheader"
              aria-colindex={i + 1 + (showSelect ? 1 : 0)}
              aria-sort={
                sorted === 'asc'
                  ? 'ascending'
                  : sorted === 'desc'
                    ? 'descending'
                    : canSort
                      ? 'none'
                      : undefined
              }
              aria-label={meta.ariaLabel}
              className={clsx('dg-virtual-th', alignClass(meta.align), canSort && 'dg-sortable')}
              onClick={canSort ? () => cycleColumnSort(table, column.id) : undefined}
            >
              <span
                className={clsx(
                  'dg-th-inner',
                  meta.align === 'right' && 'dg-th-end',
                  meta.align === 'center' && 'dg-th-center'
                )}
                // See RacTableBody / data-grid.css: mirror spacer for exact
                // label centering when the chevron is the only trailing content.
                // The virtual header renders no filter trigger.
                data-sort-affordance={canSort ? 'true' : undefined}
              >
                <span className="dg-th-label">
                  {flexRender(column.columnDef.header, header.getContext()) as ReactNode}
                </span>
                {canSort &&
                  (sorted === 'asc' ? (
                    <ChevronUp size={14} className="dg-sort-active" aria-hidden="true" />
                  ) : sorted === 'desc' ? (
                    <ChevronDown size={14} className="dg-sort-active" aria-hidden="true" />
                  ) : (
                    <ChevronsUpDown size={14} className="dg-sort-inactive" aria-hidden="true" />
                  ))}
              </span>
            </div>
          );
        })}
      </div>

      {/* Virtualized rows */}
      <div
        className="dg-virtual-list"
        style={{ height: `${virtualizer.getTotalSize()}px`, position: 'relative' }}
      >
        {virtualItems.map((vItem) => {
          const row = rows[vItem.index];
          if (!row) return null;
          return (
            <div
              key={row.id}
              id={rowDomId(vItem.index)}
              role="row"
              aria-rowindex={vItem.index + 2}
              data-index={vItem.index}
              data-active={showActiveRow && vItem.index === safeActiveIndex ? 'true' : undefined}
              data-row-state={getRowState?.(row.original)}
              data-clickable={onRowClick ? 'true' : undefined}
              ref={virtualizer.measureElement}
              className="dg-virtual-row"
              style={{
                position: 'absolute',
                top: 0,
                left: 0,
                width: '100%',
                transform: `translateY(${vItem.start}px)`,
              }}
              onClick={() => {
                setActiveIndex(vItem.index);
                onRowClick?.(row.original);
              }}
            >
              {showSelect && (
                <div className="dg-virtual-td dg-select" role="gridcell" aria-colindex={1}>
                  {/* RowSelectCheckbox already stops propagation from the row click. */}
                  <RowSelectCheckbox row={row} />
                </div>
              )}
              {row.getVisibleCells().map((cell, ci) => {
                const meta = (cell.column.columnDef.meta ?? {}) as DataGridColumnMeta;
                const isActions = cell.column.id === ACTIONS_COLUMN_ID;
                return (
                  <div
                    key={cell.id}
                    role="gridcell"
                    aria-colindex={ci + 1 + (showSelect ? 1 : 0)}
                    className={clsx('dg-virtual-td', alignClass(meta.align))}
                  >
                    {isActions && rowActions ? (
                      <span onClick={(e) => e.stopPropagation()}>
                        <RowActions
                          row={row.original}
                          actions={rowActions}
                          variant={rowActionsVariant}
                        />
                      </span>
                    ) : (
                      (flexRender(cell.column.columnDef.cell, cell.getContext()) as ReactNode)
                    )}
                  </div>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
}
