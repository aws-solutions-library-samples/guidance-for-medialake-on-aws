/**
 * Media-timeline instants are Unix-epoch NANOSECONDS as decimal strings (they do not fit
 * a double). Converted through BigInt so nothing is rounded before the division.
 */

const NS_PATTERN = /^(0|[1-9][0-9]*)$/;

/** Epoch milliseconds for a nanosecond decimal string, or `null` when it is not one. */
export function nsToEpochMs(ns: string | null | undefined): number | null {
  if (!ns || !NS_PATTERN.test(ns)) return null;
  return Number(BigInt(ns) / 1_000_000n);
}

/** `YYYY-MM-DDTHH:mm` in local time, the `datetime-local` value for an instant. */
export function toLocalInput(epochMs: number): string {
  const date = new Date(epochMs);
  const pad = (value: number) => String(value).padStart(2, '0');
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** A `datetime-local` value as Unix-epoch nanoseconds (decimal), or null when unreadable. */
export function localInputToNs(value: string): string | null {
  if (!value) return null;
  const epochMs = new Date(value).getTime();
  if (!Number.isFinite(epochMs) || epochMs < 0) return null;
  return (BigInt(Math.trunc(epochMs)) * 1_000_000n).toString();
}
