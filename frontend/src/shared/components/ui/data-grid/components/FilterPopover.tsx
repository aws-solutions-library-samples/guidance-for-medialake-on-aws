/**
 * Data Grid — per-column filter popover.
 *
 * Renders a filter trigger button (inside the column header) that opens a
 * popover of checkbox options. For P1 only the `multiselect` filter type is
 * exercised: toggling options writes a `string[]` into the column's filter
 * value via the controller's `setColumnFilter`. The column must declare
 * `filterFn: 'arrIncludesSome'` for the array value to filter rows.
 *
 * The trigger lives next to the sort chevron in `.dg-th-inner`. RAC sortable
 * column headers are pressable; the button is wrapped in a span that stops
 * click/keydown propagation so opening the filter never toggles the sort.
 *
 * The option checkboxes use `slot={null}`: although they render inside a
 * Popover dialog, that popover is still a descendant of the RAC `Table` tree,
 * which otherwise demands `slot="selection"` on a bare `Checkbox`.
 */

import { Filter } from 'lucide-react';
import { Button, Checkbox, Popover } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { Column } from '@tanstack/react-table';
import { useDataGridContext } from '../context';
import type { ColumnFilterConfig } from '../types';

interface Props<TRow> {
  column: Column<TRow, unknown>;
  config: ColumnFilterConfig;
  headerLabel: string;
  setColumnFilter: (id: string, value: unknown) => void;
}

export function FilterPopover<TRow>({ column, config, headerLabel, setColumnFilter }: Props<TRow>) {
  const { t } = useI18n('data-grid');
  const { state } = useDataGridContext<TRow>();

  // From the CONTROLLER's state, never `column.getFilterValue()`. The column is
  // reached through the stable `table` ref, so a value the React Compiler sees as
  // derived only from it is memoized on first render and never recomputes — the same
  // trap documented in `RacTableBody` and `VirtualBody`. Here it froze BOTH the option
  // checkboxes and the trigger's "this column is filtered" tint: rows filtered
  // correctly while the panel kept insisting nothing was selected, so there was no way
  // to see or un-pick an applied filter.
  const current =
    (state.columnFilters.find((f) => f.id === column.id)?.value as string[] | undefined) ?? [];

  const toggle = (value: string, checked: boolean) => {
    const next = checked ? [...current, value] : current.filter((v) => v !== value);
    setColumnFilter(column.id, next.length ? next : undefined);
  };

  return (
    <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <Popover
        trigger={
          <Button
            size="sm"
            variant="ghost"
            isIconOnly
            aria-label={`${t('FILTER.LABEL')} ${headerLabel}`}
          >
            <Filter size={14} className={current.length ? 'text-primary' : undefined} />
          </Button>
        }
      >
        <div className="flex flex-col gap-1 p-1 min-w-40">
          {config.options?.map((o) => (
            <Checkbox
              key={o.value}
              slot={null}
              isSelected={current.includes(o.value)}
              onChange={(c) => toggle(o.value, c)}
            >
              {o.label}
            </Checkbox>
          ))}
        </div>
      </Popover>
    </span>
  );
}
