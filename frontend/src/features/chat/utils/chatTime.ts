/**
 * What counts as a chat time. One rule for every list that shows one (the launcher, the Console
 * chat panel). `0` is what the sessions client stores for a time the server did not give.
 */

/** The latest time a JavaScript date can hold; anything above it makes `Intl` throw. */
const MAX_DATE_MS = 8.64e15;

/**
 * A chat time is usable when it is a finite number of milliseconds after 1970 that a date can
 * hold. A missing value, NaN, Infinity, a negative, zero or a string is not a time.
 */
export function usableTime(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 && value <= MAX_DATE_MS
    ? value
    : null;
}

/** A chat time formatted by `format`, or null for a time that is not usable (so no date is shown). */
export function dateLabelOrNull(
  timestamp: unknown,
  format: (usable: number) => string
): string | null {
  const at = usableTime(timestamp);
  return at === null ? null : format(at);
}
