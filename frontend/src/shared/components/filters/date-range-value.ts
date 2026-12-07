/**
 * Conversion between the wire-facing `CustomDateRange` and React Aria's date values.
 *
 * The public contract stays a pair of `datetime-local` strings. That is deliberate:
 * `resolveDateRange` already turns those into UTC ISO bounds for the query, callers
 * store and compare them as plain strings, and the existing tests pin that shape.
 * Swapping the CONTROL should not force a value-model migration through the feature
 * and its API layer, so the `CalendarDateTime` objects RAC needs live only inside the
 * picker.
 *
 * `parseDateTime` THROWS on anything malformed rather than returning null, and a
 * half-typed value is completely normal in a text field, so every parse here is
 * guarded. An unparseable bound degrades to "no bound" — which is also what
 * `resolveDateRange` does with it — instead of throwing during render.
 */

import { type CalendarDateTime, parseDateTime } from '@internationalized/date';

/**
 * Parse one `datetime-local` string, or `null` if it cannot be read.
 *
 * Seconds are tolerated on input (`toString()` emits them) but a value with a zone
 * offset is rejected — these are local-time strings by contract, and accepting an
 * offset here would silently mean a different instant than the field displays.
 */
export function parseLocalDateTime(value: string | undefined): CalendarDateTime | null {
  if (!value) return null;
  if (/[Zz]|[+-]\d{2}:\d{2}$/.test(value)) return null;
  try {
    return parseDateTime(value);
  } catch {
    return null;
  }
}

/** Serialise back to the `datetime-local` form the contract uses (minute precision). */
export function formatLocalDateTime(value: CalendarDateTime): string {
  // `toString()` yields `YYYY-MM-DDTHH:mm:ss`; the contract is minute-precision, and
  // keeping seconds would make otherwise-equal values compare unequal as strings.
  return value.toString().slice(0, 16);
}
