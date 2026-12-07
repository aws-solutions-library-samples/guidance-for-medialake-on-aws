/**
 * DateTimeRangeFields — a themed from/to range control, stacked vertically.
 *
 * Two single-value `DateTimePicker`s rather than one RAC `DateRangePicker`. The range
 * picker renders `start – end` inline inside a single Group, which makes the control
 * about twice the width of a normal field and forces the caller into a horizontal
 * layout — a bad fit inside a filter popover. Two stacked pickers are each the width of
 * any other input, and each end gets its own calendar, which is also what makes per-end
 * TIME editing possible: a shared popup has no way to say which bound a time applies to.
 *
 * Splitting the ends also removes a real limitation. RAC's range picker is
 * all-or-nothing about selection, so a one-sided range showed no highlight at all even
 * though the bound was still being sent. Per-end pickers each show their own selection,
 * so "everything since the incident started" now looks like what it is.
 *
 * Shared because the pair, not the field, is what repeats: the executions filter bar
 * and the audit-log filters both ask for a start and an end, and both had to re-decide
 * the same three things — which control, whether a one-sided range is allowed, and
 * what to say when neither bound is set.
 *
 * The answers encoded here:
 *
 * * A one-sided range is VALID ("everything since the incident started"), so an empty
 *   bound is never an error — the empty-both case gets a hint, not a validation message.
 * * An inverted range (`to` before `from`) IS worth saying, because it silently matches
 *   nothing and looks identical to "no results".
 */

import type { CalendarDateTime } from '@internationalized/date';

import { useI18n } from '@/i18n';
import { DateTimePicker } from '@/shared/components/ui/primitives';

import { isInvertedRange, type CustomDateRange } from './date-range';
import { formatLocalDateTime, parseLocalDateTime } from './date-range-value';

export interface DateTimeRangeFieldsProps {
  value: CustomDateRange;
  onChange: (range: CustomDateRange) => void;
  /** Label for the whole range control. */
  label?: string;
  className?: string;
}

export function DateTimeRangeFields({
  value,
  onChange,
  label,
  className,
}: DateTimeRangeFieldsProps) {
  const { t } = useI18n('common');
  const inverted = isInvertedRange(value);
  const empty = !value.from && !value.to;

  // Clearing a bound must drop the key rather than write `undefined` through, so the
  // range compares equal to a fresh `{}` and `isDateRangeActive` reads false again.
  const setBound = (bound: 'from' | 'to', next: CalendarDateTime | null) => {
    const rest = { ...value };
    if (!next) {
      delete rest[bound];
      onChange(rest);
      return;
    }
    onChange({ ...rest, [bound]: formatLocalDateTime(next) });
  };

  return (
    <div className={className}>
      {/* A group label, since the two pickers are one question. Not a `<label>`: it
          names neither field on its own, and each picker carries its own. */}
      {label && <p className="mb-2 text-sm font-medium text-[var(--color-text)]">{label}</p>}
      <div className="flex flex-col gap-2">
        <DateTimePicker
          label={t('FILTERS.RANGE_FROM')}
          value={parseLocalDateTime(value.from)}
          onChange={(next) => setBound('from', next)}
        />
        <DateTimePicker
          label={t('FILTERS.RANGE_TO')}
          value={parseLocalDateTime(value.to)}
          onChange={(next) => setBound('to', next)}
        />
      </div>
      {/* A hint, not an error: a one-sided range is a legitimate question. */}
      {empty && (
        <p className="mt-2 text-[11px] text-[var(--color-text-secondary)]">
          {t('FILTERS.CUSTOM_RANGE_HINT')}
        </p>
      )}
      {/* This one IS worth flagging — an inverted range matches nothing and is
          indistinguishable from a genuinely empty result. */}
      {inverted && (
        <p role="alert" className="text-status-error-text mt-2 text-[11px]">
          {t('FILTERS.RANGE_INVERTED')}
        </p>
      )}
    </div>
  );
}
