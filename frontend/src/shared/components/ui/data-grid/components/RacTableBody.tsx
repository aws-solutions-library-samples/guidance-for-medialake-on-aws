/**
 * Data Grid — React Aria Table render path (non-virtualized).
 *
 * RAC `Table` provides WCAG grid keyboard/focus/ARIA; TanStack owns the data
 * model (sorting/filtering/expansion/etc.). RAC's `sortDescriptor`/`onSortChange`
 * are wired to TanStack's sorting state so there is a single source of truth.
 *
 * Row expansion (P2): when `features.expansion` is on, a leading expander column
 * toggles expansion via the controller, and an expanded row is followed by a synthetic
 * full-width detail row (one `Cell colSpan={total}`) rendering `renderExpandedRow`.
 */

import type { ReactNode } from 'react';
import { ChevronDown, ChevronRight, ChevronsUpDown, ChevronUp } from 'lucide-react';
import { flexRender, type Row as TanStackRow } from '@tanstack/react-table';
import {
  Cell,
  Column,
  Row,
  Table,
  TableBody,
  TableHeader,
  type SortDescriptor,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { useDataGridContext } from '../context';
import { alignClass, tableMinWidth } from '../utils/column-helpers';
import { cycleColumnSort } from '../utils/sort';
import { FilterPopover } from './FilterPopover';
import { RowActions } from './RowActions';
import { SELECT_COLUMN_ID, SelectAllCheckbox, RowSelectCheckbox } from './SelectionColumn';
import type { DataGridColumnMeta } from '../types';
import '../styles/data-grid.css';

const ACTIONS_COLUMN_ID = '__actions';
const EXPANDER_COLUMN_ID = '__expander';
// Key for the synthetic detail row: the data row id plus a reserved suffix. The
// only collision case — a real `getRowId()` ending in this exact suffix — is
// documented as a constraint on `renderExpandedRow` in types.ts.
const DETAIL_KEY_SUFFIX = '::dg-detail';
const detailRowKey = (rowId: string) => `${rowId}${DETAIL_KEY_SUFFIX}`;

type DisplayRow<TRow> = { id: string; kind: 'data' | 'detail'; row: TanStackRow<TRow> };

export function RacTableBody<TRow>() {
  const { t } = useI18n('data-grid');
  const grid = useDataGridContext<TRow>();
  const {
    table,
    rows: modelRows,
    headerGroup,
    ariaLabel,
    features,
    rowActions,
    rowActionsVariant,
    getRowState,
    onRowClick,
    actions,
    renderExpandedRow,
    density,
  } = grid;
  const showSelect = Boolean(features.selection);
  // Select-all is meaningless when only one row can be held, and rendering it
  // implied the grid would take more than one.
  const allowsMultiSelect = features.selection !== 'single';
  const showExpand = Boolean(features.expansion && renderExpandedRow);

  const firstColId = headerGroup?.headers[0]?.column.id;
  const dataColCount = headerGroup?.headers.length ?? 0;
  // RAC's <Table> caches its column collection from the rendered <Column>
  // children and does not re-derive when the *set* of columns changes (only
  // their content). Key the table by the visible-column signature so a column
  // visibility/order change forces RAC to rebuild the collection.
  const columnSignature = headerGroup?.headers.map((h) => h.column.id).join('|') ?? '';
  const totalColCount = dataColCount + (showSelect ? 1 : 0) + (showExpand ? 1 : 0);

  // Read the sort from the CONTROLLER's state, never `table.getState()`.
  // `table` is a stable ref, so under the React Compiler a value derived only
  // from it gets memoized on first render and then never updates — the same
  // hazard already documented for `rows` below. That froze `sortDescriptor` at
  // `undefined` in the production (compiled) build, so RAC rendered
  // `aria-sort="none"` on every header even while the grid was visibly sorted
  // and our own chevron tracked it: sorting worked, but assistive tech was told
  // nothing was sorted. `state.sorting` is a real value recomputed by
  // `useDataGrid` and listed in its controller memo's dependencies.
  const sorting = grid.state.sorting?.[0];
  const sortDescriptor: SortDescriptor | undefined = sorting
    ? { column: sorting.id, direction: sorting.desc ? 'descending' : 'ascending' }
    : undefined;

  // 3-state cycle (shared with VirtualBody so behavior can't drift).
  const onSortChange = (descriptor: SortDescriptor) =>
    cycleColumnSort(table, String(descriptor.column));

  // Expansion read from the CONTROLLER's state, never `row.getIsExpanded()`. Expanding
  // does not recreate the TanStack row objects, so a value the React Compiler sees as
  // derived only from them is memoized on first render and never recomputes — the same
  // trap that froze the virtualized sort header, the column manager's checkboxes and
  // the filter popover. `state.expanded` is a real value in the controller memo's deps.
  //
  // NOT verified in a browser: the only grid using expansion (integrations) had no rows
  // in the environment available, so this is fixed by pattern rather than by repro.
  const expandedState = grid.state.expanded;
  const isRowExpanded = (rowId: string) => expandedState === true || expandedState[rowId] === true;

  // Interleave a synthetic detail row after each expanded data row. Iterate the
  // controller's `rows` (recomputed by useDataGrid when the source data changes)
  // rather than calling `table.getRowModel()` here: the latter is an opaque call
  // on a stable `table` ref, so the React Compiler can't see the data changed and
  // memoizes this component's output, leaving the grid stale on live updates.
  const displayRows: DisplayRow<TRow>[] = [];
  for (const row of modelRows) {
    displayRows.push({ id: row.id, kind: 'data', row });
    if (showExpand && isRowExpanded(row.id)) {
      displayRows.push({ id: detailRowKey(row.id), kind: 'detail', row });
    }
  }
  // RAC's <TableBody> render-prop caches its rendered rows by item key and only
  // re-renders them when `dependencies` change. A same-key React Query refetch
  // (e.g. a live WebSocket update) swaps `row.original` under stable row ids, so
  // without a content-aware dependency the rendered cells stay stale even though
  // TanStack already holds the fresh data. Build a signature from each row's id
  // plus its currently-rendered cell values so any add/remove/reorder OR
  // in-place content change re-renders the affected rows.
  //
  // Selection is deliberately NOT in here: it is not cell content, and adding it did
  // not work anyway (the compiler memoizes anything it sees as derived only from the
  // row objects, which selection does not recreate). `RowSelectCheckbox` subscribes to
  // selection through context instead, which re-renders it regardless of this cache.
  const rowsRenderSignature = displayRows
    .map((r) =>
      r.kind === 'detail'
        ? r.id
        : `${r.id}:${r.row
            .getVisibleCells()
            .map((c) => {
              const v = c.getValue();
              return v == null ? '' : String(v);
            })
            .join(',')}`
    )
    .join('|');

  // The expander and select tracks are sized in CSS (`.dg-expander` 2.5rem, `.dg-select`
  // 2.75rem); they count toward the minimum too or the first data column loses that much.
  const minWidth = tableMinWidth([
    ...(showExpand ? ['2.5rem'] : []),
    ...(showSelect ? ['2.75rem'] : []),
    ...(headerGroup?.headers ?? []).map(
      (header) => (header.column.columnDef.meta as DataGridColumnMeta | undefined)?.width
    ),
  ]);

  return (
    <div className="dg-scroll" data-density={density}>
      <Table
        key={columnSignature}
        aria-label={ariaLabel}
        className="dg-table"
        style={minWidth ? { minWidth } : undefined}
        sortDescriptor={sortDescriptor}
        onSortChange={features.sorting ? onSortChange : undefined}
      >
        <TableHeader>
          {showExpand && (
            <Column
              id={EXPANDER_COLUMN_ID}
              className="dg-th dg-expander"
              aria-label={t('EXPANSION.EXPAND_ROW')}
            >
              <span aria-hidden="true" />
            </Column>
          )}
          {showSelect && (
            <Column
              id={SELECT_COLUMN_ID}
              className="dg-th dg-select"
              aria-label={allowsMultiSelect ? undefined : t('SELECTION.COLUMN')}
            >
              {allowsMultiSelect ? (
                <SelectAllCheckbox selection={grid.selection} />
              ) : (
                <span aria-hidden="true" />
              )}
            </Column>
          )}
          {headerGroup?.headers.map((header) => {
            const column = header.column;
            const meta = (column.columnDef.meta ?? {}) as DataGridColumnMeta;
            const canSort = Boolean(features.sorting && column.getCanSort());
            const showFilter = Boolean(
              features.columnFilters && meta.filter && column.id !== ACTIONS_COLUMN_ID
            );
            return (
              <Column
                key={header.id}
                id={column.id}
                isRowHeader={column.id === firstColId}
                allowsSorting={canSort}
                aria-label={meta.ariaLabel}
                className={clsx('dg-th', alignClass(meta.align))}
                style={meta.width ? { width: meta.width } : undefined}
              >
                {header.isPlaceholder ? null : (
                  <span
                    className={clsx(
                      'dg-th-inner',
                      meta.align === 'right' && 'dg-th-end',
                      meta.align === 'center' && 'dg-th-center'
                    )}
                    // Marks a centered header whose trailing content is the sort
                    // chevron ALONE, so the stylesheet can add a mirror spacer
                    // and centre the label exactly (see data-grid.css). A filter
                    // trigger is a Button of unknown width, so a header carrying
                    // one keeps the group-centred behaviour.
                    data-sort-affordance={canSort && !showFilter ? 'true' : undefined}
                  >
                    <span className="dg-th-label">
                      {flexRender(column.columnDef.header, header.getContext()) as ReactNode}
                    </span>
                    {canSort &&
                      // Same source as `sortDescriptor` above, not
                      // `column.getIsSorted()`. That call currently returns the right
                      // answer here only because RAC re-renders these headers when the
                      // `sortDescriptor` PROP changes; it is the identical
                      // stable-ref derivation that froze the virtualized header, so it
                      // survives by luck rather than by design.
                      (sorting?.id === column.id && !sorting.desc ? (
                        <ChevronUp size={14} className="dg-sort-active" aria-hidden="true" />
                      ) : sorting?.id === column.id && sorting.desc ? (
                        <ChevronDown size={14} className="dg-sort-active" aria-hidden="true" />
                      ) : (
                        <ChevronsUpDown size={14} className="dg-sort-inactive" aria-hidden="true" />
                      ))}
                    {showFilter && meta.filter && (
                      <FilterPopover
                        column={column}
                        config={meta.filter}
                        headerLabel={String(column.columnDef.header ?? column.id)}
                        setColumnFilter={actions.setColumnFilter}
                      />
                    )}
                  </span>
                )}
              </Column>
            );
          })}
        </TableHeader>
        {/*
          Dynamic `items`+render-prop with a content-aware `dependencies`: RAC
          caches its row/cell collection per item key and won't re-render a row
          whose `row.original` changed under a stable key unless a value in
          `dependencies` changes. `rowsRenderSignature` folds each row's rendered
          cell values in, so a live React Query refetch (which updates TanStack's
          data under stable ids) forces RAC to re-derive the affected rows.
        */}
        {/* `headerGroup` too: a consumer that rebuilds its columns to fold in data
            that arrives later (asset names for ids) changes what a cell RENDERS without
            changing the row's cell VALUES, which TanStack caches per row, so the
            signature alone left those cells stale under the React Compiler. The
            controller rebuilds `headerGroup` whenever the column set changes. */}
        <TableBody items={displayRows} dependencies={[rowsRenderSignature, headerGroup]}>
          {(item) =>
            item.kind === 'detail' ? (
              <Row
                id={item.id}
                className="dg-row dg-detail-row"
                aria-label={t('EXPANSION.DETAILS')}
              >
                <Cell className="dg-detail-cell" colSpan={totalColCount}>
                  {renderExpandedRow?.(item.row.original)}
                </Cell>
              </Row>
            ) : (
              <Row
                id={item.id}
                className="dg-row"
                data-row-state={getRowState?.(item.row.original)}
                data-clickable={onRowClick ? 'true' : undefined}
                onAction={onRowClick ? () => onRowClick(item.row.original) : undefined}
              >
                {showExpand && (
                  <Cell className="dg-td dg-expander">
                    {item.row.getCanExpand() ? (
                      // Stop propagation so toggling does not also activate the row.
                      <span
                        onClick={(e) => e.stopPropagation()}
                        onKeyDown={(e) => e.stopPropagation()}
                      >
                        <button
                          type="button"
                          className="dg-expander-btn"
                          aria-label={
                            isRowExpanded(item.row.id)
                              ? t('EXPANSION.COLLAPSE_ROW')
                              : t('EXPANSION.EXPAND_ROW')
                          }
                          aria-expanded={isRowExpanded(item.row.id)}
                          onClick={() => item.row.toggleExpanded()}
                        >
                          <ChevronRight
                            size={16}
                            className={clsx(
                              'dg-expander-icon',
                              isRowExpanded(item.row.id) && 'dg-expander-open'
                            )}
                            aria-hidden="true"
                          />
                        </button>
                      </span>
                    ) : null}
                  </Cell>
                )}
                {showSelect && (
                  <Cell className="dg-td dg-select">
                    <RowSelectCheckbox row={item.row} />
                  </Cell>
                )}
                {item.row.getVisibleCells().map((cell) => {
                  const meta = (cell.column.columnDef.meta ?? {}) as DataGridColumnMeta;
                  const isActions = cell.column.id === ACTIONS_COLUMN_ID;
                  return (
                    <Cell key={cell.id} className={clsx('dg-td', alignClass(meta.align))}>
                      {isActions && rowActions ? (
                        <RowActions
                          row={item.row.original}
                          actions={rowActions}
                          variant={rowActionsVariant}
                        />
                      ) : (
                        (flexRender(cell.column.columnDef.cell, cell.getContext()) as ReactNode)
                      )}
                    </Cell>
                  );
                })}
              </Row>
            )
          }
        </TableBody>
      </Table>
    </div>
  );
}
