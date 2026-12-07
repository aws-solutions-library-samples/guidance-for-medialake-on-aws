/**
 * KeyValueField — editor for a `keyvalue` node field (a flat string map).
 *
 * Five shipped nodes declare a `keyvalue` field — `analyze-image.slots`,
 * `analyze-text.slots`, `generate-text.slots`, `send-email.attachments` and
 * `store-embeddings.metadata` — and the node form rendered every one of them as
 * an "unsupported field type" chip. So those fields were not merely ugly: they
 * were unconfigurable from the UI, and the only way to set one was to hand-edit
 * the pipeline JSON.
 *
 * The committed value is a plain object, which is what the manifests declare
 * (`store-embeddings.metadata` defaults to `{}`). Rows are LOCAL state, because
 * an object cannot represent a half-typed row: a key being renamed is briefly
 * empty or duplicated, and reducing that to an object on every keystroke would
 * drop or merge the user's in-progress row. Only complete, non-duplicate rows
 * are committed.
 *
 * Values are STRINGS by contract — `KeyValueFieldConfig.defaultValue` is
 * `Record<string, string>` and the backend's `KEYVALUE` descriptor carries no
 * value schema of its own. A non-string arriving from hand-edited pipeline JSON
 * is therefore out-of-contract; it is shown as its JSON text so the author can
 * see and correct it, and editing any row commits the whole map as strings. That
 * is deliberate: silently round-tripping a value this editor cannot represent
 * would make the field lie about what it will save.
 */

import { useCallback, useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { Button, Input, Label } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export interface KeyValueFieldProps {
  label: string;
  description?: string;
  /** Current value — an object, or anything else while it is unusable. */
  value: unknown;
  onChange: (value: Record<string, string>) => void;
  required?: boolean;
  disabled?: boolean;
  error?: string;
  showError?: boolean;
  labelId?: string;
  descriptionId?: string;
  errorId?: string;
}

interface Row {
  /** Stable across renders so a row keeps focus while its key is edited. */
  id: string;
  key: string;
  value: string;
}

let rowSeq = 0;
const nextRowId = () => `kv-${(rowSeq += 1)}`;

/** Rows from a committed object. Non-string values are shown as their JSON. */
function toRows(value: unknown): Row[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return [];
  return Object.entries(value as Record<string, unknown>).map(([key, raw]) => ({
    id: nextRowId(),
    key,
    value: typeof raw === 'string' ? raw : JSON.stringify(raw),
  }));
}

/** Commit-ready object: complete rows only, first occurrence of a key wins. */
function toObject(rows: Row[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const row of rows) {
    const key = row.key.trim();
    if (!key || key in out) continue;
    out[key] = row.value;
  }
  return out;
}

/** Stable string for comparing the committed value against what we emitted. */
function serialize(value: unknown): string {
  return JSON.stringify(value && typeof value === 'object' && !Array.isArray(value) ? value : {});
}

export function KeyValueField({
  label,
  description,
  value,
  onChange,
  required,
  disabled,
  error,
  showError,
  labelId,
  descriptionId,
  errorId,
}: KeyValueFieldProps) {
  const { t } = useI18n('workflows');
  const [rows, setRows] = useState<Row[]>(() => toRows(value));
  // Re-seed only when the committed value changes from OUTSIDE this component (a
  // reset, or loading another node). Done by adjusting state DURING render —
  // React's sanctioned pattern for deriving from changed props — rather than in
  // an effect, which would commit the stale rows first and re-render.
  const [lastCommitted, setLastCommitted] = useState<string>(() => serialize(value));
  const incoming = serialize(value);
  if (incoming !== lastCommitted) {
    setLastCommitted(incoming);
    setRows(toRows(value));
  }

  const commit = useCallback(
    (next: Row[]) => {
      setRows(next);
      const object = toObject(next);
      setLastCommitted(JSON.stringify(object));
      onChange(object);
    },
    [onChange]
  );

  const duplicateKeys = new Set(
    rows.map((r) => r.key.trim()).filter((k, i, all) => k !== '' && all.indexOf(k) !== i)
  );

  return (
    <div className="flex flex-col gap-1">
      <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>

      <div className="flex flex-col gap-2 rounded-lg border border-[var(--surface-border)] p-2">
        {rows.length === 0 && (
          <p className="text-xs text-[var(--color-text-secondary)]">{t('FORM.KEY_VALUE_EMPTY')}</p>
        )}

        {rows.map((row, index) => {
          const isDuplicate = row.key.trim() !== '' && duplicateKeys.has(row.key.trim());
          return (
            <div key={row.id} className="flex items-start gap-2">
              <div className="flex-1">
                <Input
                  aria-label={t('FORM.KEY_VALUE_KEY_LABEL', { index: index + 1 })}
                  placeholder={t('FORM.KEY_VALUE_KEY_PLACEHOLDER')}
                  value={row.key}
                  onChange={(next) =>
                    commit(rows.map((r) => (r.id === row.id ? { ...r, key: next } : r)))
                  }
                  disabled={disabled}
                  className={isDuplicate ? 'border-danger' : ''}
                />
                {isDuplicate && (
                  <p className="text-xs text-danger">{t('FORM.KEY_VALUE_DUPLICATE')}</p>
                )}
              </div>
              <div className="flex-1">
                <Input
                  aria-label={t('FORM.KEY_VALUE_VALUE_LABEL', { index: index + 1 })}
                  placeholder={t('FORM.KEY_VALUE_VALUE_PLACEHOLDER')}
                  value={row.value}
                  onChange={(next) =>
                    commit(rows.map((r) => (r.id === row.id ? { ...r, value: next } : r)))
                  }
                  disabled={disabled}
                />
              </div>
              <Button
                variant="ghost"
                size="sm"
                isIconOnly
                aria-label={t('FORM.KEY_VALUE_REMOVE', { key: row.key || String(index + 1) })}
                isDisabled={disabled}
                onPress={() => commit(rows.filter((r) => r.id !== row.id))}
              >
                <Trash2 size={14} aria-hidden="true" />
              </Button>
            </div>
          );
        })}

        <div>
          <Button
            variant="ghost"
            size="sm"
            isDisabled={disabled}
            onPress={() => commit([...rows, { id: nextRowId(), key: '', value: '' }])}
          >
            <Plus size={14} aria-hidden="true" className="mr-1" />
            {t('FORM.KEY_VALUE_ADD')}
          </Button>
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

export default KeyValueField;
