/** The short time on a launcher session row: relative under a day, else a short date. */
import { usableTime } from '@/features/chat/utils/chatTime';

const DAY_MS = 24 * 60 * 60 * 1000;
const HOUR_MS = 60 * 60 * 1000;
const MINUTE_MS = 60 * 1000;
export { usableTime };

/** Newest first; a chat with no usable time goes last, in its original order. */
export function newestFirst(a: unknown, b: unknown): number {
  const x = usableTime(a);
  const y = usableTime(b);
  if (x === null && y === null) return 0;
  if (x === null) return 1;
  if (y === null) return -1;
  return y - x;
}

/**
 * `now` and `at` are epoch milliseconds. The date form uses the browser's time zone, which is the
 * user's. A time in the future (clock skew) reads as "now". A value that is not a usable time
 * gives an empty string, never a throw.
 *
 * "short" with "always" reads "il y a 2 h" and "2 hr. ago", not "-2 h". Under a minute "auto"
 * says "now" ("maintenant"), not "this minute".
 */
export function shortTime(now: number, at: unknown, locale?: string): string {
  const time = usableTime(at);
  if (time === null) return '';
  const age = Math.max(0, now - time);
  if (age >= DAY_MS) {
    return new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short' }).format(time);
  }
  const always = new Intl.RelativeTimeFormat(locale, { numeric: 'always', style: 'short' });
  if (age >= HOUR_MS) return always.format(-Math.floor(age / HOUR_MS), 'hour');
  if (age >= MINUTE_MS) return always.format(-Math.floor(age / MINUTE_MS), 'minute');
  return new Intl.RelativeTimeFormat(locale, { numeric: 'auto', style: 'short' }).format(
    0,
    'second'
  );
}
