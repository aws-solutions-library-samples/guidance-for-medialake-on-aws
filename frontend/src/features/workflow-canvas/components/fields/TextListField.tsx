/**
 * TextListField — editor for an `array` field whose items are text (`items: text`).
 *
 * A list of strings used to fall into the JSON editor, so an S3 connector's include
 * patterns had to be typed as `["media/", "raw/"]`. This renders one text input per
 * entry with add / remove buttons, each row named after the field ("Include 1").
 *
 * Rows are LOCAL state, like KeyValueField's: a list being edited legitimately holds a
 * blank row (just added, or emptied before typing its replacement), and committing that
 * would put an empty pattern into the value. Only non-blank rows are committed, trimmed,
 * so the value is always a `string[]` the schema accepts. `maxItems` caps the rows.
 */

import { useCallback, useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { Button, Input, Label } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export interface TextListFieldProps {
  label: string;
  description?: string;
  /** Current value — a string list, or anything else while it is unusable. */
  value: unknown;
  onChange: (value: string[]) => void;
  required?: boolean;
  disabled?: boolean;
  /** The most entries the field accepts; the add button stops there. */
  maxItems?: number | null;
  placeholder?: string;
  error?: string;
  showError?: boolean;
  labelId?: string;
  descriptionId?: string;
  errorId?: string;
}

interface Row {
  /** Stable across renders so a row keeps focus while it is edited. */
  id: string;
  text: string;
}

let rowSeq = 0;
const nextRowId = () => `tl-${(rowSeq += 1)}`;

/** The committed list: non-blank entries, trimmed. Anything else reads as empty. */
function toList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => (typeof item === 'string' ? item : JSON.stringify(item)));
}

function toRows(value: unknown): Row[] {
  return toList(value).map((text) => ({ id: nextRowId(), text }));
}

function commitList(rows: Row[]): string[] {
  return rows.map((row) => row.text.trim()).filter((text) => text !== '');
}

export function TextListField({
  label,
  description,
  value,
  onChange,
  required,
  disabled,
  maxItems,
  placeholder,
  error,
  showError,
  labelId,
  descriptionId,
  errorId,
}: TextListFieldProps) {
  const { t } = useI18n('workflows');
  const [rows, setRows] = useState<Row[]>(() => toRows(value));
  // Re-seed only when the committed value changes from OUTSIDE (a reset, another
  // record): adjusted during render, as KeyValueField does, not in an effect.
  const [lastCommitted, setLastCommitted] = useState<string>(() => JSON.stringify(toList(value)));
  const incoming = JSON.stringify(toList(value));
  if (incoming !== lastCommitted) {
    setLastCommitted(incoming);
    setRows(toRows(value));
  }

  const commit = useCallback(
    (next: Row[]) => {
      setRows(next);
      const list = commitList(next);
      setLastCommitted(JSON.stringify(list));
      onChange(list);
    },
    [onChange]
  );

  const atLimit = typeof maxItems === 'number' && rows.length >= maxItems;

  return (
    <div className="flex flex-col gap-1">
      <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>

      <div className="flex flex-col gap-2 rounded-lg border border-[var(--surface-border)] p-2">
        {rows.length === 0 && (
          <p className="text-xs text-[var(--color-text-secondary)]">{t('FORM.TEXT_LIST_EMPTY')}</p>
        )}

        {rows.map((row, index) => (
          <div key={row.id} className="flex items-center gap-2">
            <div className="flex-1">
              <Input
                aria-label={t('FORM.TEXT_LIST_ITEM_LABEL', { label, index: index + 1 })}
                placeholder={placeholder}
                value={row.text}
                onChange={(next) =>
                  commit(rows.map((r) => (r.id === row.id ? { ...r, text: next } : r)))
                }
                disabled={disabled}
              />
            </div>
            <Button
              variant="ghost"
              size="sm"
              isIconOnly
              aria-label={t('FORM.TEXT_LIST_REMOVE', { label, index: index + 1 })}
              isDisabled={disabled}
              onPress={() => commit(rows.filter((r) => r.id !== row.id))}
            >
              <Trash2 size={14} aria-hidden="true" />
            </Button>
          </div>
        ))}

        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            isDisabled={disabled || atLimit}
            aria-label={t('FORM.TEXT_LIST_ADD_LABEL', { label })}
            onPress={() => setRows([...rows, { id: nextRowId(), text: '' }])}
          >
            <Plus size={14} aria-hidden="true" className="mr-1" />
            {t('FORM.TEXT_LIST_ADD')}
          </Button>
          {atLimit && (
            <span className="text-xs text-[var(--color-text-secondary)]">
              {t('FORM.TEXT_LIST_MAX', { count: maxItems })}
            </span>
          )}
        </div>
      </div>

      {description && (
        <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
          {description}
        </p>
      )}
      {showError && (
        <p id={errorId} className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}

export default TextListField;
