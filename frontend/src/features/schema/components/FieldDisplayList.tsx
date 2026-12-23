/**
 * One group of the block screen's field rows, reorderable by drag (lazy chunk).
 *
 * The `@dnd-kit` list for `Shown on cards` or `Under more`. It is the **default export** so
 * `DraftEditor` can `React.lazy` it and keep `@dnd-kit/{core,sortable,modifiers}` out of the
 * base bundle, the way the data grid's column list does. Unlike that list it takes the
 * keyboard sensor as well: this is an authoring surface and the grip is its only way to
 * reorder. Space lifts a row, the arrow keys move it, Space drops it, Escape cancels, and a
 * screen reader hears where the row is, in the user's language.
 *
 * One list is one sortable context, so a row cannot be dragged into the other group: the
 * switch is the one way to fold a field.
 */

import { useEffect, useRef, type CSSProperties, type ReactNode } from 'react';
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useSensor,
  useSensors,
  type Announcements,
  type DragEndEvent,
} from '@dnd-kit/core';
import { restrictToVerticalAxis } from '@dnd-kit/modifiers';
import {
  SortableContext,
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable';
import { GripVertical } from 'lucide-react';

import { useI18n } from '@/i18n';

export interface FieldDisplayItem {
  /** The field's saved name: the id the order is made of. */
  id: string;
  /** The text a screen reader and the grip's label name the row by. */
  label: string;
  content: ReactNode;
}

interface FieldDisplayListProps {
  items: FieldDisplayItem[];
  /** The list's accessible name, `Shown on cards` or `Under more`. */
  label: string;
  rowClassName: string;
  /** The grip is drawn but does nothing: a save is in flight, or the person may not change it. */
  isDisabled: boolean;
  /** Why the grip does nothing, shown as its title while it is disabled. */
  disabledReason?: string;
  /** Move the row at `from` to `to`, inside this list. */
  onMove: (from: number, to: number, id: string) => void;
}

/**
 * Serialize `useSortable`'s transform to a CSS `transform` string, as
 * `@dnd-kit/utilities`' `CSS.Transform.toString` does. Inlined because that package is a
 * non-hoisted transitive dependency of `@dnd-kit/sortable`.
 */
function transformToString(
  transform: { x: number; y: number; scaleX: number; scaleY: number } | null
): string | undefined {
  if (!transform) return undefined;
  const { x, y, scaleX, scaleY } = transform;
  return `translate3d(${x}px, ${y}px, 0) scaleX(${scaleX}) scaleY(${scaleY})`;
}

function SortableRow({
  item,
  className,
  isDisabled,
  disabledReason,
  gripRef,
}: {
  item: FieldDisplayItem;
  className: string;
  isDisabled: boolean;
  disabledReason?: string;
  gripRef: (node: HTMLButtonElement | null) => void;
}) {
  const { t } = useI18n(['schema']);
  const {
    attributes,
    listeners,
    setNodeRef,
    setActivatorNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({ id: item.id, disabled: isDisabled });
  const style: CSSProperties = {
    transform: transformToString(transform),
    transition,
    zIndex: isDragging ? 1 : undefined,
  };
  return (
    <li ref={setNodeRef} style={style} className={className} data-field={item.id}>
      <button
        type="button"
        {...attributes}
        {...listeners}
        ref={(node) => {
          setActivatorNodeRef(node);
          gripRef(node);
        }}
        // Not a native `disabled`: that would drop focus from the grip of a row that was just
        // moved, while its save is in flight. `useSortable` withholds the listeners instead.
        aria-disabled={isDisabled || undefined}
        title={isDisabled ? disabledReason : undefined}
        aria-label={t('DISPLAY.GRIP_LABEL', { field: item.label })}
        className="mt-1 flex h-6 w-6 shrink-0 cursor-grab items-center justify-center rounded text-text-secondary hover:text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
      >
        <GripVertical size={14} aria-hidden="true" />
      </button>
      {item.content}
    </li>
  );
}

export default function FieldDisplayList({
  items,
  label,
  rowClassName,
  isDisabled,
  disabledReason,
  onMove,
}: FieldDisplayListProps) {
  const { t } = useI18n(['schema']);
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates })
  );
  const grips = useRef(new Map<string, HTMLButtonElement>());
  const focusId = useRef<string | null>(null);

  // The row keeps focus where it landed: the list reorders, the grip that moved is refocused.
  useEffect(() => {
    if (focusId.current === null) return;
    grips.current.get(focusId.current)?.focus();
    focusId.current = null;
  });

  const ids = items.map((item) => item.id);
  const nameOf = (id: string | number) => items.find((item) => item.id === id)?.label ?? String(id);
  const positionOf = (id: string | number) => ids.indexOf(String(id)) + 1;
  const total = ids.length;

  const announcements: Announcements = {
    onDragStart: ({ active }) =>
      t('DISPLAY.PICKED_UP', { field: nameOf(active.id), position: positionOf(active.id), total }),
    onDragOver: ({ active, over }) =>
      over
        ? t('DISPLAY.MOVED', { field: nameOf(active.id), position: positionOf(over.id), total })
        : undefined,
    onDragEnd: ({ active, over }) =>
      t('DISPLAY.DROPPED', {
        field: nameOf(active.id),
        position: positionOf(over?.id ?? active.id),
        total,
      }),
    onDragCancel: ({ active }) =>
      t('DISPLAY.CANCELLED', {
        field: nameOf(active.id),
        position: positionOf(active.id),
        total,
      }),
  };

  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id) return;
    const from = ids.indexOf(String(active.id));
    const to = ids.indexOf(String(over.id));
    if (from < 0 || to < 0) return;
    focusId.current = String(active.id);
    onMove(from, to, String(active.id));
  };

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      modifiers={[restrictToVerticalAxis]}
      onDragEnd={onDragEnd}
      accessibility={{
        announcements,
        screenReaderInstructions: { draggable: t('DISPLAY.DRAG_INSTRUCTIONS') },
      }}
    >
      <SortableContext items={ids} strategy={verticalListSortingStrategy}>
        <ul className="space-y-2" aria-label={label}>
          {items.map((item) => (
            <SortableRow
              key={item.id}
              item={item}
              className={rowClassName}
              isDisabled={isDisabled}
              disabledReason={disabledReason}
              gripRef={(node) => {
                if (node) grips.current.set(item.id, node);
                else grips.current.delete(item.id);
              }}
            />
          ))}
        </ul>
      </SortableContext>
    </DndContext>
  );
}
