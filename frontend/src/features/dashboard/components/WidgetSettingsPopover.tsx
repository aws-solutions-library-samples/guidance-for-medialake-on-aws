/**
 * WidgetSettingsPopover — schema-driven numeric widget settings.
 *
 * Renders a small gear popover next to the widget's filter slot exposing the
 * numeric fields of the definition's `configSchema` (today: `maxItems` on
 * every widget). Values persist through the same plumbing as filters
 * (saveWidgetFilter → config.filters.<key>), which the useWidgetConfig
 * resolution chain reads above the server defaults.
 *
 * Driven entirely by the server schema — a new numeric config field appears
 * here with zero client changes.
 */

import { useState } from 'react';
import { SlidersHorizontal } from 'lucide-react';
import { Button, Input, Popover } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { NumericConfigField } from '../utils/configSchema';

/** "maxItems" -> "MAX_ITEMS" for i18n lookup, mirroring the filter slot. */
function constantCase(fieldKey: string): string {
  return fieldKey
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[-\s]+/g, '_')
    .toUpperCase();
}

/** Title-case fallback for unmapped field keys. */
function titleCase(fieldKey: string): string {
  return fieldKey.charAt(0).toUpperCase() + fieldKey.slice(1);
}

function clamp(value: number, min?: number, max?: number): number {
  let result = value;
  if (min !== undefined) result = Math.max(min, result);
  if (max !== undefined) result = Math.min(max, result);
  return result;
}

interface NumericFieldInputProps {
  field: NumericConfigField;
  value: number | undefined;
  onCommit: (value: number) => void;
  label: string;
}

function NumericFieldInput({ field, value, onCommit, label }: NumericFieldInputProps) {
  const initial = value ?? field.default;
  const [text, setText] = useState(initial !== undefined ? String(initial) : '');

  const commit = () => {
    const parsed = Number.parseInt(text, 10);
    if (Number.isNaN(parsed)) {
      // Revert to the last known value instead of committing garbage.
      setText(initial !== undefined ? String(initial) : '');
      return;
    }
    const clamped = clamp(parsed, field.min, field.max);
    setText(String(clamped));
    if (clamped !== initial) {
      onCommit(clamped);
    }
  };

  return (
    <div className="flex items-center justify-between gap-3 text-sm text-text">
      <span className="whitespace-nowrap">{label}</span>
      <div className="w-20 shrink-0">
        <Input
          type="number"
          size="sm"
          inputMode="numeric"
          value={text}
          onChange={setText}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              commit();
            }
          }}
          aria-label={label}
        />
      </div>
    </div>
  );
}

interface WidgetSettingsPopoverProps {
  /** Numeric fields extracted from the definition's configSchema. */
  fields: NumericConfigField[];
  /** Resolved current values (filters/config chain) keyed by field key. */
  currentValues: Record<string, unknown>;
  /** Persist a changed setting (same plumbing as filter changes). */
  onChange: (key: string, value: number) => void;
}

export function WidgetSettingsPopover({
  fields,
  currentValues,
  onChange,
}: WidgetSettingsPopoverProps) {
  const { t } = useI18n('dashboard');

  if (fields.length === 0) return null;

  return (
    <Popover
      placement="bottom end"
      aria-label={t('SETTINGS.TITLE')}
      className="p-3"
      trigger={
        <Button variant="ghost" size="sm" className="px-1.5" aria-label={t('SETTINGS.TITLE')}>
          <SlidersHorizontal className="w-3.5 h-3.5 text-text-secondary" />
        </Button>
      }
    >
      <div className="flex flex-col gap-2 min-w-[12rem]">
        <p className="text-xs font-medium text-text-secondary uppercase tracking-wider">
          {t('SETTINGS.TITLE')}
        </p>
        {fields.map((field) => (
          <NumericFieldInput
            key={field.key}
            field={field}
            value={
              typeof currentValues[field.key] === 'number'
                ? (currentValues[field.key] as number)
                : undefined
            }
            onCommit={(value) => onChange(field.key, value)}
            label={t(`SETTINGS.${constantCase(field.key)}`, {
              defaultValue: titleCase(field.key),
            })}
          />
        ))}
      </div>
    </Popover>
  );
}
