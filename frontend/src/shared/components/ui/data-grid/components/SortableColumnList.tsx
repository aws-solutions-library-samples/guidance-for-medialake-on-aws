/**
 * Data Grid — sortable column list (lazy chunk).
 *
 * The `@dnd-kit`-powered list rendered inside the {@link ColumnManager}
 * popover. It is the **default export** so `ColumnManager` can `React.lazy`
 * it, keeping `@dnd-kit/{core,sortable,modifiers}` out of the base bundle.
 *
 * Reordering is list-only (drag a row's grip handle up/down). Dropping writes
 * the new id order to the controller via `actions.reorderColumns`, which feeds
 * TanStack's `columnOrder` state. The built-in `__select` / `__actions`
 * columns are excluded because they are structural and not user-reorderable.
 */

import type { CSSProperties } from 'react';
import { DndContext, closestCenter, type DragEndEvent } from '@dnd-kit/core';
import { restrictToVerticalAxis } from '@dnd-kit/modifiers';
import { SortableContext, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { GripVertical } from 'lucide-react';
import { Button, Checkbox } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useDataGridContext } from '../context';

/**
 * Serialize `useSortable`'s transform to a CSS `transform` string, matching
 * `@dnd-kit/utilities`' `CSS.Transform.toString`. Inlined because that package
 * is a non-hoisted transitive dep of `@dnd-kit/sortable` and is not directly
 * resolvable from this module under Node/TS resolution.
 */
function transformToString(
  transform: { x: number; y: number; scaleX: number; scaleY: number } | null
): string | undefined {
  if (!transform) return undefined;
  const { x, y, scaleX, scaleY } = transform;
  return `translate3d(${x}px, ${y}px, 0) scaleX(${scaleX}) scaleY(${scaleY})`;
}

/**
 * The row's presentation, shared by the draggable and static variants.
 *
 * Split in two because `useSortable` is a hook and cannot be called conditionally: a
 * grid that opts into `columnVisibility` without `reordering` must render no grip at
 * all, not a dead one.
 */
function ItemBody({
  label,
  visible,
  canHide,
  onToggle,
}: {
  label: string;
  visible: boolean;
  canHide: boolean;
  onToggle: () => void;
}) {
  const { t } = useI18n('data-grid');
  return (
    <Checkbox
      isSelected={visible}
      isDisabled={!canHide}
      onChange={onToggle}
      aria-label={t('COLUMN.TOGGLE', { column: label })}
      className="w-full min-w-0"
    >
      <span className="min-w-0 text-left leading-5">{label}</span>
    </Checkbox>
  );
}

interface ItemProps {
  id: string;
  label: string;
  visible: boolean;
  canHide: boolean;
  onToggle: () => void;
}

function SortableItem({ id, ...rest }: ItemProps) {
  const { t } = useI18n('data-grid');
  const { attributes, listeners, setNodeRef, transform, transition } = useSortable({ id });

  const style: CSSProperties = {
    transform: transformToString(transform),
    transition,
  };

  return (
    <div
      ref={setNodeRef}
      style={style}
      className="grid grid-cols-[1.25rem_minmax(0,1fr)] items-center gap-2 px-2 py-1"
    >
      <button
        {...attributes}
        {...listeners}
        aria-label={t('COLUMN.REORDER', { column: rest.label })}
        className="flex h-5 w-5 cursor-grab items-center justify-center text-text-secondary"
      >
        <GripVertical size={14} />
      </button>
      <ItemBody {...rest} />
    </div>
  );
}

function StaticItem(props: ItemProps) {
  return (
    <div className="grid grid-cols-[1.25rem_minmax(0,1fr)] items-center gap-2 px-2 py-1">
      <span aria-hidden="true" />
      <ItemBody {...props} />
    </div>
  );
}

export default function SortableColumnList<TRow>() {
  const { t } = useI18n('data-grid');
  const { table, actions, state, features } = useDataGridContext<TRow>();

  // Visibility-only grids get the same panel without drag affordances.
  const canReorder = Boolean(features.reordering);

  // Visibility and order come from the CONTROLLER's state, never from
  // `column.getIsVisible()` / the order of `table.getAllLeafColumns()`. `table` is a
  // stable ref, so values the React Compiler sees as derived only from it are
  // memoized on first render and never recompute — the same trap documented in
  // `RacTableBody` and `VirtualBody`. Here it meant every checkbox stayed ticked
  // while the columns behind them actually hid and showed: the toggle worked, the
  // panel just never admitted which columns were off.
  const leafColumns = table
    .getAllLeafColumns()
    .filter((column) => column.id !== '__select' && column.id !== '__actions');

  // `columnOrder` is authoritative when set; ids missing from it keep their natural
  // position after the ones it lists. Non-hideable data columns remain visible in
  // this menu as checked/disabled static rows; built-in Actions stays absent.
  const ordered = state.columnOrder.length
    ? [
        ...state.columnOrder
          .map((id) => leafColumns.find((c) => c.id === id))
          .filter((c): c is (typeof leafColumns)[number] => c != null),
        ...leafColumns.filter((c) => !state.columnOrder.includes(c.id)),
      ]
    : leafColumns;

  const locked = ordered.filter((column) => !column.getCanHide());
  const center = ordered.filter((column) => column.getCanHide());
  const order = center.map((column) => column.id);

  const onDragEnd = (e: DragEndEvent) => {
    const { active, over } = e;
    if (!over || active.id === over.id) return;
    const oldIndex = order.indexOf(String(active.id));
    const newIndex = order.indexOf(String(over.id));
    if (oldIndex === -1 || newIndex === -1) return;
    const next = [...order];
    next.splice(newIndex, 0, next.splice(oldIndex, 1)[0]);
    actions.reorderColumns(next);
  };

  const rowFor = (column: (typeof leafColumns)[number]) => ({
    id: column.id,
    label: String(column.columnDef.header ?? column.id),
    // TanStack's convention: visible unless explicitly false.
    visible: state.columnVisibility[column.id] !== false,
    canHide: column.getCanHide(),
    onToggle: () => actions.toggleColumnVisibility(column.id),
  });
  const lockedRows = locked.map(rowFor);
  const centerRows = center.map(rowFor);
  const rows = [...lockedRows, ...centerRows];

  return (
    <div className="min-w-56">
      {canReorder ? (
        <>
          {lockedRows.map((row) => (
            <StaticItem key={row.id} {...row} />
          ))}
          <DndContext
            collisionDetection={closestCenter}
            modifiers={[restrictToVerticalAxis]}
            onDragEnd={onDragEnd}
          >
            <SortableContext items={order} strategy={verticalListSortingStrategy}>
              {centerRows.map((row) => (
                <SortableItem key={row.id} {...row} />
              ))}
            </SortableContext>
          </DndContext>
        </>
      ) : (
        rows.map((row) => <StaticItem key={row.id} {...row} />)
      )}
      <Button size="sm" variant="ghost" className="mt-1 w-full" onPress={actions.resetColumns}>
        {t('COLUMN.RESET')}
      </Button>
    </div>
  );
}
