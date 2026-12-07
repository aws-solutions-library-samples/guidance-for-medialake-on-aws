/**
 * ChecklistEditor — add / remove / reorder review-type checklist items.
 *
 * Basic reorder via up/down controls (no drag-and-drop, no import/export).
 * Each item carries a stable `id`, an editable `label`, and a
 * `required` toggle. The parent owns the array; this component emits the next
 * array on every change. Disabled wholesale for built-in (`isSystem`) types.
 */

import { useCallback } from 'react';
import { ArrowDown, ArrowUp, Plus, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Checkbox, Input } from '@/shared/components/ui/primitives';
import type { ChecklistItem } from '../../types/review';

export interface ChecklistEditorProps {
  items: ChecklistItem[];
  onChange: (items: ChecklistItem[]) => void;
  /** Read-only (built-in types); hides the controls. */
  disabled?: boolean;
}

/** Generate a stable client-side id for a new checklist item. */
function newItemId(): string {
  return `chk_${crypto.randomUUID()}`;
}

export function ChecklistEditor({ items, onChange, disabled = false }: ChecklistEditorProps) {
  const { t } = useI18n(['review', 'common']);

  const addItem = useCallback(() => {
    onChange([...items, { id: newItemId(), label: '', description: '', required: false }]);
  }, [items, onChange]);

  const removeItem = useCallback(
    (id: string) => {
      onChange(items.filter((item) => item.id !== id));
    },
    [items, onChange]
  );

  const updateItem = useCallback(
    (id: string, patch: Partial<ChecklistItem>) => {
      onChange(items.map((item) => (item.id === id ? { ...item, ...patch } : item)));
    },
    [items, onChange]
  );

  const move = useCallback(
    (index: number, delta: number) => {
      const target = index + delta;
      if (target < 0 || target >= items.length) return;
      const next = [...items];
      const [moved] = next.splice(index, 1);
      next.splice(target, 0, moved);
      onChange(next);
    },
    [items, onChange]
  );

  return (
    <div className="space-y-2" data-testid="checklist-editor">
      {items.length === 0 && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('ADMIN.TYPES.FORM.CHECKLIST_EMPTY')}
        </p>
      )}

      {items.map((item, index) => (
        <div
          key={item.id}
          className="flex items-start gap-2 rounded-lg border border-border bg-surface/60 p-2"
          data-testid="checklist-item"
        >
          <div className="flex-1 space-y-2">
            <Input
              aria-label={t('ADMIN.TYPES.FORM.CHECKLIST_LABEL')}
              placeholder={t('ADMIN.TYPES.FORM.CHECKLIST_LABEL_PLACEHOLDER')}
              value={item.label}
              onChange={(value) => updateItem(item.id, { label: value })}
              isDisabled={disabled}
            />
            <Checkbox
              isSelected={item.required}
              onChange={(isSelected) => updateItem(item.id, { required: isSelected })}
              isDisabled={disabled}
            >
              {t('ADMIN.TYPES.FORM.CHECKLIST_REQUIRED')}
            </Checkbox>
          </div>

          {!disabled && (
            <div className="flex shrink-0 flex-col gap-1">
              <Button
                variant="ghost"
                size="sm"
                aria-label={t('ADMIN.TYPES.FORM.CHECKLIST_MOVE_UP')}
                isDisabled={index === 0}
                onPress={() => move(index, -1)}
              >
                <ArrowUp className="h-4 w-4" aria-hidden="true" />
              </Button>
              <Button
                variant="ghost"
                size="sm"
                aria-label={t('ADMIN.TYPES.FORM.CHECKLIST_MOVE_DOWN')}
                isDisabled={index === items.length - 1}
                onPress={() => move(index, 1)}
              >
                <ArrowDown className="h-4 w-4" aria-hidden="true" />
              </Button>
              <Button
                variant="ghost"
                size="sm"
                aria-label={t('ADMIN.TYPES.FORM.CHECKLIST_REMOVE')}
                onPress={() => removeItem(item.id)}
              >
                <Trash2 className="h-4 w-4 text-danger" aria-hidden="true" />
              </Button>
            </div>
          )}
        </div>
      ))}

      {!disabled && (
        <Button variant="ghost" size="sm" onPress={addItem}>
          <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('ADMIN.TYPES.FORM.CHECKLIST_ADD')}
        </Button>
      )}
    </div>
  );
}
