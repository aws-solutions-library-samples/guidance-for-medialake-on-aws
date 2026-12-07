/**
 * Date-range filter model — pure, so it can be tested and memoised without React.
 *
 * Separate from `DateRangeFilter.tsx` because {@link resolveDateRange} MUST be
 * memoised on the selection by its caller rather than called during render: a
 * relative preset resolves against `Date.now()`, and a moving value in a query key
 * refetches on every render.
 */

/** A relative window offered as a preset. `hours: null` means "no bound". */
export interface DateRangePreset {
  id: string;
  hours: number | null;
}

/** The custom (absolute) selection. Values are `datetime-local` strings, local time. */
export interface CustomDateRange {
  from?: string;
  to?: string;
}

export const CUSTOM_RANGE_ID = 'custom';

/**
 * Convert the current selection into absolute ISO bounds for the wire.
 *
 * Custom values come from `datetime-local`, which carries no zone, so `new Date(...)`
 * reads them in the user's own timezone — what they actually typed — and
 * `toISOString()` converts to UTC. That is the fix for the two bare `date` inputs this
 * replaced, which were widened to UTC day boundaries and so shifted a reader in UTC-5
 * by five hours when they asked for "today".
 *
 * An unparseable custom value is dropped rather than sent: a malformed date string
 * makes OpenSearch reject the whole query, which the API surfaces as a 503 — i.e. a
 * typo would be reported to the user as an outage.
 */
export function resolveDateRange(
  presets: readonly DateRangePreset[],
  value: string,
  custom: CustomDateRange,
  unfilteredId: string
): { startTimeAfter?: string; startTimeBefore?: string } {
  if (value === CUSTOM_RANGE_ID) {
    const from = custom.from ? new Date(custom.from) : undefined;
    const to = custom.to ? new Date(custom.to) : undefined;
    return {
      ...(from && !Number.isNaN(from.valueOf()) ? { startTimeAfter: from.toISOString() } : {}),
      ...(to && !Number.isNaN(to.valueOf()) ? { startTimeBefore: to.toISOString() } : {}),
    };
  }
  if (value === unfilteredId) return {};
  const preset = presets.find((p) => p.id === value);
  if (!preset?.hours) return {};
  return {
    startTimeAfter: new Date(Date.now() - preset.hours * 60 * 60 * 1000).toISOString(),
  };
}

/**
 * True when the selection actually narrows anything — drives the trigger badge and
 * whether a chip is shown.
 *
 * Custom counts as active only once a bound is entered: selecting "Custom" and typing
 * nothing filters nothing, so badging it would claim a narrowing that is not happening.
 */
export function isDateRangeActive(
  value: string,
  custom: CustomDateRange,
  unfilteredId: string
): boolean {
  if (value === CUSTOM_RANGE_ID) return Boolean(custom.from || custom.to);
  return value !== unfilteredId;
}

/**
 * True when both bounds are set and the end precedes the start.
 *
 * Worth surfacing to the user, unlike a one-sided range: an inverted range matches
 * nothing, which on screen is indistinguishable from a genuinely empty result. An
 * unparseable bound returns false rather than guessing — `resolveDateRange` drops it
 * before it reaches the wire, so there is nothing to warn about.
 */
export function isInvertedRange(range: CustomDateRange): boolean {
  if (!range.from || !range.to) return false;
  const from = new Date(range.from);
  const to = new Date(range.to);
  if (Number.isNaN(from.valueOf()) || Number.isNaN(to.valueOf())) return false;
  return to < from;
}
