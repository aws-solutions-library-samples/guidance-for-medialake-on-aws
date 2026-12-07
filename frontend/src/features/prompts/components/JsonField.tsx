/**
 * JsonField — a textarea for an *opaque* JSON value.
 *
 * Used for every embedded JSON Schema in a prompt (`jsonSchema`, `inputSchema`,
 * a segment definition's `fields`). Those are edited as raw text on purpose: the
 * backend never case-converts their inner keys, so a structured form would have
 * to guess at an author's property naming. Text in, text out, parsed on commit.
 *
 * Invalid JSON is surfaced but never silently dropped — the caller is told the
 * value is unparseable (`onChange(null, false)`) so it can block the save instead
 * of writing `null` over the author's work.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { TextArea } from '@/shared/components/ui/primitives';

interface JsonFieldProps {
  label: string;
  value: Record<string, unknown> | null | undefined;
  /** `isValid: false` means the text is unparseable — do not save. */
  onChange: (value: Record<string, unknown> | null, isValid: boolean) => void;
  isDisabled?: boolean;
  rows?: number;
  placeholder?: string;
  description?: string;
}

function serialize(value: Record<string, unknown> | null | undefined): string {
  if (value === null || value === undefined) return '';
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return '';
  }
}

export function JsonField({
  label,
  value,
  onChange,
  isDisabled = false,
  rows = 8,
  placeholder,
  description,
}: JsonFieldProps) {
  const { t } = useI18n('prompts');
  const serialized = serialize(value);
  const [text, setText] = useState(serialized);
  const [seeded, setSeeded] = useState(serialized);
  const [error, setError] = useState(false);

  // Re-seed during render — not in an effect — when the incoming value actually
  // changes (a reload, or a switch to another segment). Comparing against the last
  // seeded serialization is what keeps a background refetch from discarding
  // in-progress typing that has not been committed yet.
  if (serialized !== seeded) {
    setText(serialized);
    setSeeded(serialized);
    setError(false);
  }

  const handleChange = (next: string) => {
    setText(next);
    if (!next.trim()) {
      setError(false);
      onChange(null, true);
      return;
    }
    try {
      const parsed: unknown = JSON.parse(next);
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setError(true);
        onChange(null, false);
        return;
      }
      setError(false);
      onChange(parsed as Record<string, unknown>, true);
    } catch {
      setError(true);
      onChange(null, false);
    }
  };

  return (
    <div className="space-y-1">
      <TextArea
        label={label}
        value={text}
        onChange={handleChange}
        rows={rows}
        placeholder={placeholder}
        isDisabled={isDisabled}
        className="font-mono text-xs"
      />
      {error ? (
        <p className="text-xs text-status-error-text">{t('EDITOR.INVALID_JSON_OBJECT')}</p>
      ) : description ? (
        <p className="text-xs text-text-secondary">{description}</p>
      ) : null}
    </div>
  );
}
