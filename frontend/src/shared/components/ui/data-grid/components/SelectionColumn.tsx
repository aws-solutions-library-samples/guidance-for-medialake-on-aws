/**
 * Data Grid — selection column controls.
 *
 * Selection is driven by TanStack Table (not RAC's own selection): the header
 * checkbox toggles all rows, each row checkbox toggles itself. The per-row
 * wrapper stops click/keydown propagation so toggling a checkbox never triggers
 * the row's `onRowClick` action.
 *
 * `slot={null}` opts the checkbox out of RAC's built-in table-selection slot:
 * inside a RAC `Table`, a bare `Checkbox` otherwise demands `slot="selection"`
 * (and would target RAC's own selection model, which we don't use here).
 */

import { Checkbox } from '@/shared/components/ui/primitives';
import type { Row } from '@tanstack/react-table';
import { useI18n } from '@/i18n';
import { useDataGridContext } from '../context';
import type { RowId, SelectionApi } from '../types';

export const SELECT_COLUMN_ID = '__select';

/**
 * Header select-all.
 *
 * Reads `isAllSelected` / `isIndeterminate` from the CONTROLLER, not from
 * `table.getIsAllRowsSelected()`. `table` is a stable ref, so a value derived only
 * from it can be memoized on first render and never update under the React Compiler —
 * the same hazard `RacTableBody` documents for `rows` and `sortDescriptor`. The
 * controller's `selection` facade is recomputed from real state.
 */
export function SelectAllCheckbox({ selection }: { selection: SelectionApi }) {
  const { t } = useI18n('data-grid');
  return (
    <Checkbox
      slot={null}
      aria-label={t('SELECTION.SELECT_ALL')}
      isSelected={selection.isAllSelected}
      isIndeterminate={selection.isIndeterminate}
      onChange={selection.toggleAll}
    />
  );
}

/**
 * Per-row checkbox.
 *
 * Reads selection from CONTEXT, not from `row.getIsSelected()`. RAC's `<TableBody>`
 * caches its rendered rows and only rebuilds them when `dependencies` change, so a
 * value passed down through that cached render can be served stale — which is exactly
 * what happened: the row was genuinely selected (the bulk bar counted it) while its
 * checkbox never drew the tick. A context consumer re-renders whenever the controller
 * changes, regardless of what cached the element above it.
 *
 * The wrapper stops click/keydown propagation so toggling never also triggers the
 * row's `onRowClick`.
 */
export function RowSelectCheckbox<TRow>({ row }: { row: Row<TRow> }) {
  const { t } = useI18n('data-grid');
  const { selection } = useDataGridContext<TRow>();
  return (
    <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <Checkbox
        slot={null}
        aria-label={t('SELECTION.SELECT_ROW')}
        isSelected={selection.has(row.id as RowId)}
        onChange={(checked) => row.toggleSelected(checked)}
      />
    </span>
  );
}
