/**
 * DateRangeFilter — relative presets plus an absolute custom range, in one popover.
 *
 * Presets are the default because they are the question an operator actually has
 * ("what broke in the last hour"), and because a relative window has no timezone to
 * get wrong. The two bare `<input type="date">` fields this replaces were widened to
 * UTC day boundaries, so a reader in UTC-5 asking for "today" silently got a window
 * shifted five hours from their own day.
 *
 * Custom exists because a preset list cannot answer "what happened during the
 * incident on the 14th". It uses `datetime-local`, which is timezone-correct by
 * construction: the browser presents the user's own clock and
 * {@link resolveDateRange} converts to UTC for the wire, instead of pretending a
 * bare date means midnight UTC.
 */

import { Popover, Radio, RadioGroup } from '@/shared/components/ui/primitives';

import { DateTimeRangeFields } from './DateTimeRangeFields';
import { FilterAxisHeading } from './FilterCheckboxList';
import { FilterTrigger } from './FilterTrigger';
import {
  CUSTOM_RANGE_ID,
  isDateRangeActive,
  type CustomDateRange,
  type DateRangePreset,
} from './date-range';

export interface DateRangeFilterProps {
  label: string;
  presets: readonly DateRangePreset[];
  /** Selected preset id, or {@link CUSTOM_RANGE_ID}. */
  value: string;
  onChange: (id: string) => void;
  custom: CustomDateRange;
  onCustomChange: (range: CustomDateRange) => void;
  /** Preset id treated as "no filter" — its selection shows no badge. */
  unfilteredId: string;
  /** Translated label for a preset id. */
  presetLabel: (id: string) => string;
  customLabel: string;
  /** See {@link FilterTriggerProps.presentation}. */
  presentation?: 'inline' | 'field';
}

export function DateRangeFilter({
  label,
  presets,
  value,
  onChange,
  custom,
  onCustomChange,
  unfilteredId,
  presetLabel,
  customLabel,
  presentation = 'inline',
}: DateRangeFilterProps) {
  const active = isDateRangeActive(value, custom, unfilteredId);

  return (
    <Popover
      aria-label={label}
      trigger={
        <FilterTrigger
          label={label}
          activeCount={active ? 1 : 0}
          presentation={presentation}
          // The selected preset IS the value, so it reads as the summary directly —
          // "Last 24 hours" rather than "1 selected".
          valueLabel={
            presentation === 'field'
              ? value === CUSTOM_RANGE_ID
                ? customLabel
                : presetLabel(value)
              : undefined
          }
        />
      }
    >
      <div className="min-w-60 p-2">
        <RadioGroup
          aria-label={label}
          value={value}
          onChange={onChange}
          className="flex flex-col gap-1.5"
        >
          <FilterAxisHeading>{label}</FilterAxisHeading>
          {presets.map((preset) => (
            <Radio key={preset.id} value={preset.id}>
              {presetLabel(preset.id)}
            </Radio>
          ))}
          <Radio value={CUSTOM_RANGE_ID}>{customLabel}</Radio>
        </RadioGroup>

        {/* Only rendered when Custom is chosen: two empty date fields sitting under
            a selected preset invite the reader to fill them in and wonder why
            nothing happens.

            No `label` — the selected radio directly above already says "Custom
            range…", and each bound now carries its own From/To label, so passing one
            here printed the same phrase twice in a row. */}
        {value === CUSTOM_RANGE_ID && (
          <DateTimeRangeFields
            className="border-surface-border mt-2 border-t pt-2"
            value={custom}
            onChange={onCustomChange}
          />
        )}
      </div>
    </Popover>
  );
}
