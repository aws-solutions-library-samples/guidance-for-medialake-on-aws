/**
 * WidgetFilterSlot — renders generic filter dropdowns from server filterSchema.
 *
 * Driven entirely by the definition's filterSchema — zero per-widget filter UI.
 * Selections persist via saveWidgetFilter plumbing.
 *
 * A filter field is an enum array (`type: 'array'` + `items.enum`) and renders
 * as a multi-select. That is the only shape: one control, so a widget header
 * reads as one row of matching affordances. A field without an enum renders
 * nothing (forward-compatible).
 */

import { useCallback } from 'react';
import { ChevronDown } from 'lucide-react';
import { Button, Menu } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { clsx } from 'clsx';
import type { FilterFieldSchema } from '../api/types';

interface WidgetFilterSlotProps {
  filterSchema: Record<string, FilterFieldSchema>;
  currentFilters: Record<string, unknown>;
  onFilterChange: (filterKey: string, value: unknown) => void;
  className?: string;
}

/** Title-case a camelCase/snake_case field key for display fallback. */
function titleCase(fieldKey: string): string {
  return fieldKey.charAt(0).toUpperCase() + fieldKey.slice(1);
}

/**
 * Convert a field key to CONSTANT_CASE for i18n lookup so it matches the
 * FILTERS.* keys in the dashboard locale files. A plain toUpperCase() maps
 * "assetType" to "ASSETTYPE" and misses the "ASSET_TYPE" translation; this
 * inserts the word boundary first: "assetType"/"asset-type" -> "ASSET_TYPE",
 * "status" -> "STATUS".
 */
function constantCase(fieldKey: string): string {
  return fieldKey
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[-\s]+/g, '_')
    .toUpperCase();
}

/** Humanize a raw enum value for display fallback: "timed_out" -> "Timed Out". */
function humanizeOption(value: string): string {
  return value
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

/** The selected option values for a field. */
function toSelection(value: unknown, fallback: unknown): string[] {
  const raw = Array.isArray(value) ? value : fallback;
  if (!Array.isArray(raw)) return [];
  return raw.filter((entry): entry is string => typeof entry === 'string' && entry !== '');
}

interface EnumFilterProps {
  label: string;
  options: string[];
  selected: string[];
  onChange: (value: string[]) => void;
  /** Maps a raw option value to its display label (localized/humanized). */
  formatOption: (option: string) => string;
}

function EnumFilter({ label, options, selected, onChange, formatOption }: EnumFilterProps) {
  const handleSelectionChange = useCallback(
    (keys: Set<string> | 'all') => {
      onChange(keys === 'all' ? options : [...keys]);
    },
    [onChange, options]
  );

  return (
    <Menu>
      <Button size="sm" variant="ghost" className="gap-1 px-2 text-xs" aria-label={label}>
        <span className="truncate max-w-[8rem]">
          {label}
          {selected.length > 0 && ` (${selected.length})`}
        </span>
        <ChevronDown className="w-3.5 h-3.5 text-text-secondary flex-shrink-0" />
      </Button>
      <Menu.Popover placement="bottom end">
        <Menu.Menu
          aria-label={label}
          selectionMode="multiple"
          selectedKeys={selected}
          onSelectionChange={handleSelectionChange}
        >
          {options.map((option) => (
            <Menu.Item key={option} id={option}>
              {formatOption(option)}
            </Menu.Item>
          ))}
        </Menu.Menu>
      </Menu.Popover>
    </Menu>
  );
}

export function WidgetFilterSlot({
  filterSchema,
  currentFilters,
  onFilterChange,
  className,
}: WidgetFilterSlotProps) {
  const { t } = useI18n('dashboard');

  const entries = Object.entries(filterSchema);
  if (entries.length === 0) return null;

  // Display label for a raw option value: prefer an i18n entry
  // (FILTERS.OPTIONS.<CONSTANT_CASE>), fall back to a humanized form so
  // unmapped values still render friendly (e.g. "timed_out" -> "Timed Out")
  // rather than the raw enum token.
  const formatOption = (option: string) =>
    t(`FILTERS.OPTIONS.${constantCase(option)}`, { defaultValue: humanizeOption(option) });

  return (
    <div className={clsx('flex items-center gap-1', className)}>
      {entries.map(([fieldKey, field]) => {
        const options = field.items?.enum ?? [];
        if (options.length === 0) return null;

        const label =
          field.label ??
          t(`FILTERS.${constantCase(fieldKey)}`, {
            defaultValue: titleCase(fieldKey),
          });

        return (
          <EnumFilter
            key={fieldKey}
            label={label}
            options={options}
            selected={toSelection(currentFilters[fieldKey], field.default)}
            onChange={(value) => onFilterChange(fieldKey, value)}
            formatOption={formatOption}
          />
        );
      })}
    </div>
  );
}
