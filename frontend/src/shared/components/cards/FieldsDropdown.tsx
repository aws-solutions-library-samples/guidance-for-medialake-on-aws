/**
 * FieldsDropdown — ordered visible-field editor for asset cards.
 *
 * Driven by FIELD_REGISTRY and the v1 ordered-fields store API. Each
 * registry field row has a visibility checkbox; VISIBLE fields also get a
 * grip drag-handle for drag-and-drop reordering (their order is the
 * card's render order) — powered by @dnd-kit, mirroring the data-grid's
 * SortableColumnList. Keyboard reordering: focus the handle, Space/Enter
 * to lift, arrows to move, Space/Enter to drop. Reset restores defaults.
 */

import type { CSSProperties } from 'react';
import { clsx } from 'clsx';
import {
  DndContext,
  closestCenter,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
} from '@dnd-kit/core';
import { restrictToVerticalAxis, restrictToParentElement } from '@dnd-kit/modifiers';
import {
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
  sortableKeyboardCoordinates,
} from '@dnd-kit/sortable';
import { SlidersHorizontal, GripVertical } from 'lucide-react';
import { Button, Popover, Checkbox } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useAssetFields, useCardPreferencesActions } from '@/stores/cardPreferencesStore';
import { FIELD_REGISTRY, DEFAULT_ASSET_FIELD_ORDER, type MetadataFieldId } from './fields/registry';

export interface FieldsDropdownProps {
  className?: string;
  /** Restrict the editable fields (defaults to the full registry). */
  availableFields?: MetadataFieldId[];
}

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

// SortableFieldRow — visible field with grip handle + checkbox

function SortableFieldRow({
  id,
  label,
  onToggle,
}: {
  id: MetadataFieldId;
  label: string;
  onToggle: (checked: boolean) => void;
}) {
  const { t } = useI18n('common');
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id,
  });

  const style: CSSProperties = {
    transform: transformToString(transform),
    transition,
  };

  return (
    <li
      ref={setNodeRef}
      style={style}
      className={clsx(
        'flex items-center gap-1.5 rounded-lg px-1.5 py-1 hover:bg-[var(--surface-bg-hover)]',
        isDragging && 'z-10 bg-[var(--surface-bg-hover)] shadow-md'
      )}
      data-testid={`field-row-${id}`}
    >
      <button
        type="button"
        {...attributes}
        {...listeners}
        aria-label={t('ACTIONS.DRAG_TO_REORDER', { item: label })}
        className={clsx(
          'shrink-0 rounded p-0.5 text-text-secondary/60',
          'hover:text-text-secondary focus-visible:text-text-secondary',
          isDragging ? 'cursor-grabbing' : 'cursor-grab'
        )}
        data-testid={`field-drag-${id}`}
      >
        <GripVertical className="h-3.5 w-3.5" />
      </button>
      <Checkbox isSelected onChange={onToggle} aria-label={label}>
        <span className="text-sm text-text">{label}</span>
      </Checkbox>
    </li>
  );
}

// FieldsDropdown

export function FieldsDropdown({ className, availableFields }: FieldsDropdownProps) {
  const { t } = useI18n(['assets', 'common']);
  const assetFields = useAssetFields();
  const { setFieldVisible, moveField, setFields, resetFields } = useCardPreferencesActions();

  const editable = availableFields ?? DEFAULT_ASSET_FIELD_ORDER;

  // Visible fields first (in their render order), hidden fields after
  // (in canonical order) — the list always shows every editable field.
  const visible = assetFields.filter((id) => editable.includes(id));
  const hidden = editable.filter((id) => !assetFields.includes(id));

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates })
  );

  const onDragEnd = (e: DragEndEvent) => {
    const { active, over } = e;
    if (!over || active.id === over.id) return;
    // moveField removes then inserts at the target's ORIGINAL index —
    // exactly @dnd-kit's arrayMove semantics.
    const toIndex = assetFields.indexOf(String(over.id) as MetadataFieldId);
    if (toIndex === -1) return;
    moveField('asset', String(active.id), toIndex);
  };

  return (
    <Popover
      placement="bottom end"
      className={className}
      trigger={
        <Button
          variant="ghost"
          size="sm"
          aria-label={t('common:LABELS.METADATA_FIELDS')}
          data-testid="fields-dropdown-trigger"
        >
          <SlidersHorizontal className="h-4 w-4" />
          <span className="hidden sm:inline">{t('common:LABELS.FIELDS')}</span>
        </Button>
      }
    >
      <div className="flex w-64 flex-col gap-1 p-2" data-testid="fields-dropdown-panel">
        <div className="flex items-center justify-between px-1 pb-1">
          <span className="text-xs font-medium uppercase tracking-wide text-text-secondary">
            {t('common:LABELS.FIELDS')}
          </span>
          <div className="flex gap-1">
            <Button
              variant="ghost"
              size="sm"
              className="!h-6 !px-1.5 text-xs"
              onPress={() => setFields('asset', [...editable])}
              data-testid="fields-select-all"
            >
              {t('common:ACTIONS.SELECT_ALL')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="!h-6 !px-1.5 text-xs"
              onPress={() => resetFields('asset')}
              data-testid="fields-reset"
            >
              {t('common:ACTIONS.RESET')}
            </Button>
          </div>
        </div>

        <ul className="flex flex-col gap-0.5">
          <DndContext
            sensors={sensors}
            collisionDetection={closestCenter}
            modifiers={[restrictToVerticalAxis, restrictToParentElement]}
            onDragEnd={onDragEnd}
          >
            <SortableContext items={visible} strategy={verticalListSortingStrategy}>
              {visible.map((id) => (
                <SortableFieldRow
                  key={id}
                  id={id}
                  label={t(FIELD_REGISTRY[id].labelKey)}
                  onToggle={(checked) => setFieldVisible('asset', id, checked)}
                />
              ))}
            </SortableContext>
          </DndContext>

          {hidden.length > 0 && visible.length > 0 && (
            <li aria-hidden="true" className="mx-1 my-1 border-t border-[var(--surface-border)]" />
          )}

          {hidden.map((id) => (
            <li
              key={id}
              className={clsx(
                'flex items-center gap-1.5 rounded-lg px-1.5 py-1',
                'opacity-70 hover:bg-[var(--surface-bg-hover)] hover:opacity-100'
              )}
              data-testid={`field-row-${id}`}
            >
              {/* Spacer aligns hidden rows with the grip-handled visible rows. */}
              <span aria-hidden="true" className="w-[18px] shrink-0" />
              <Checkbox
                isSelected={false}
                onChange={(checked) => setFieldVisible('asset', id, checked)}
                aria-label={t(FIELD_REGISTRY[id].labelKey)}
              >
                <span className="text-sm text-text-secondary">
                  {t(FIELD_REGISTRY[id].labelKey)}
                </span>
              </Checkbox>
            </li>
          ))}
        </ul>
      </div>
    </Popover>
  );
}
