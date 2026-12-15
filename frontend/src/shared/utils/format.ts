/**
 * Locale-aware date and number formatting.
 *
 * All formatters resolve their locale from the active i18n language so a
 * French-UI user sees French dates/numbers regardless of their OS locale, and show
 * times in the user's chosen time zone (`timeZone.ts`; the device's by default).
 * Prefer these helpers over raw `Date#toLocale*` / `Intl.*` calls, which
 * default to the browser locale and drift from the selected language.
 */

import i18n from '@/i18n/i18n';
import { deviceTimeZone, preferredTimeZone } from './timeZone';

/** Resolve the active UI locale (e.g. "en", "fr"), falling back to "en". */
/**
 * The locale to format in — guaranteed to be a tag ``Intl`` accepts.
 *
 * ``i18n.language`` can carry whatever the environment detected, and not every such
 * string is a valid BCP-47 tag: a POSIX-style ``en-US@posix`` makes every ``Intl``
 * constructor throw ``RangeError: Invalid language tag``, which took out a whole page
 * (the templates entry detail) rather than one date. Validate once, fall back to
 * ``en`` when the tag is unusable, and remember the answer.
 */
let localeCache: { raw: string; resolved: string } | null = null;

function activeLocale(): string {
  const raw = i18n?.language || 'en';
  if (localeCache?.raw === raw) return localeCache.resolved;
  let resolved = raw;
  try {
    new Intl.DateTimeFormat(raw);
  } catch {
    resolved = 'en';
  }
  localeCache = { raw, resolved };
  return resolved;
}

/** `options` with the user's time zone, unless the caller pinned one (e.g. UTC). */
function inUserZone(options: Intl.DateTimeFormatOptions): Intl.DateTimeFormatOptions {
  const zone = preferredTimeZone();
  return zone && !options.timeZone ? { ...options, timeZone: zone } : options;
}

/** Coerce a Date | string | number into a Date, or null if invalid. */
function toDate(value: Date | string | number | null | undefined): Date | null {
  if (value == null) return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/**
 * Format a date (no time) using the active locale.
 * Returns an empty string for nullish/invalid input.
 */
export function formatDate(
  value: Date | string | number | null | undefined,
  options: Intl.DateTimeFormatOptions = { year: 'numeric', month: 'short', day: 'numeric' }
): string {
  const date = toDate(value);
  if (!date) return '';
  return new Intl.DateTimeFormat(activeLocale(), inUserZone(options)).format(date);
}

/** A release date as the contract writes it: a calendar day, or that day widened to midnight UTC. */
const RELEASE_DAY_RE = /^\d{4}-\d{2}-\d{2}(?:T00:00:00(?:\.0+)?Z)?$/;

/**
 * Format a release date (`released_at`) for display.
 *
 * Release dates are calendar days: `2026-09-19` on disk, widened to
 * `2026-09-19T00:00:00Z` on the wire. Rendering that instant in the viewer's zone
 * would show "Sep 18, 5:00 PM" to anyone west of UTC — the wrong day, plus a time
 * that carries no information. A day-granular value is therefore formatted as that
 * UTC calendar day; a genuine instant (an in-app publish stamped `now`) falls back
 * to the viewer's local date, which is the day it actually happened for them.
 * Returns an empty string for nullish/invalid input.
 */
export function formatReleaseDate(value: string | null | undefined): string {
  if (!value) return '';
  if (RELEASE_DAY_RE.test(value)) {
    const date = toDate(value.length === 10 ? `${value}T00:00:00Z` : value);
    if (!date) return '';
    return new Intl.DateTimeFormat(activeLocale(), {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      timeZone: 'UTC',
    }).format(date);
  }
  return formatDate(value);
}

/**
 * Full timestamp — to the second, in the viewer's own timezone, with the zone named.
 *
 * For a `title`/tooltip beside a shortened date: the cell says "Aug 22, 2026", this
 * says which moment that was. The zone name is the point of it — every timestamp on
 * the wire is UTC, so without it a reader cannot tell whether a date near midnight
 * is theirs or the server's. The zone is the user's chosen one, else the device's.
 *
 * Returns an empty string for nullish/invalid input, so it can be handed straight to
 * `title` without a guard (an empty title renders no tooltip).
 */
export function formatTimestampFull(value: Date | string | number | null | undefined): string {
  const date = toDate(value);
  if (!date) return '';
  return new Intl.DateTimeFormat(
    activeLocale(),
    inUserZone({
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      timeZoneName: 'short',
    })
  ).format(date);
}

/**
 * Format a date and time using the active locale.
 * Returns an empty string for nullish/invalid input.
 */
export function formatDateTime(
  value: Date | string | number | null | undefined,
  options: Intl.DateTimeFormatOptions = {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }
): string {
  const date = toDate(value);
  if (!date) return '';
  return new Intl.DateTimeFormat(activeLocale(), inUserZone(options)).format(date);
}

/**
 * Format only the time portion using the active locale.
 * Returns an empty string for nullish/invalid input.
 */
export function formatTime(
  value: Date | string | number | null | undefined,
  options: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit' }
): string {
  const date = toDate(value);
  if (!date) return '';
  return new Intl.DateTimeFormat(activeLocale(), inUserZone(options)).format(date);
}

/**
 * Format a number using the active locale (thousands separators, etc.).
 * Returns an empty string for nullish/non-finite input.
 */
export function formatNumber(
  value: number | null | undefined,
  options?: Intl.NumberFormatOptions
): string {
  if (value == null || !Number.isFinite(value)) return '';
  return new Intl.NumberFormat(activeLocale(), options).format(value);
}

/**
 * Default fraction digits for money. SIX, not two.
 *
 * A single model invocation routinely costs a fraction of a cent, so rounding to
 * cents renders every real invocation as "$0.00" — which reads as "this is free"
 * rather than "this is small". Six places is the smallest width that keeps a
 * per-turn Bedrock cost visible while staying readable in a table.
 */
const MONEY_FRACTION_DIGITS = 6;

/**
 * Smallest amount six decimal places can represent.
 *
 * Anything nonzero below half of this rounds to "$0.000000", which asserts the
 * thing was free. A per-call cost at small token counts genuinely lands here (a
 * 6-in/2-out Nova Micro turn costs about $0.00000049), so this is the common case
 * for a single invocation and not an edge case.
 */
const MONEY_EPSILON = 10 ** -MONEY_FRACTION_DIGITS;

/**
 * A complete decimal number, optionally signed, with no trailing junk.
 *
 * `Number.parseFloat` stops at the first invalid character, so it reads "1.25USD"
 * as 1.25 and `Number.isFinite` accepts it. A corrupted cost value would then
 * render as a plausible amount. Exponent form is accepted because a backend that
 * serialises a very small rate can emit it.
 */
const DECIMAL_PATTERN = /^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i;

/**
 * Format a money amount using the active locale and real currency formatting.
 *
 * Accepts a STRING as well as a number, because every cost API in this platform
 * returns decimal strings: the backend totals in `Decimal`/integer picos and
 * stringifies so precision survives the wire, and parsing is deliberately
 * deferred to the moment of display. Amounts must never be accumulated in
 * JavaScript — pass the backend's own total, not a re-addition of the rows.
 *
 * Locale-aware via `Intl`, so a French UI gets "0,001234 $US" rather than the
 * "$0.001234" that a hardcoded symbol and `toFixed` would produce.
 *
 * A decimal STRING is passed through to `Intl` unparsed, which preserves it
 * exactly. Parsing first would round it to a double: `9007199254740993.000001`
 * becomes `…994`, changing a displayed total. `Intl` accepts the string form, so
 * the number is only ever derived for range checks, never for display.
 *
 * @param value  Decimal string or number. Nullish, malformed, or non-finite
 *   yields "". A partially-numeric string like "1.25USD" is malformed: it is a
 *   corrupt cost value, and rendering the part that happened to parse would
 *   silently show a wrong amount.
 * @param currency ISO 4217 code. An unknown code falls back to a plain decimal
 *   with the code appended, because `Intl` throws on an invalid currency and a
 *   cost table must not blank out because one row carried an odd code.
 */
export function formatCurrency(
  value: string | number | null | undefined,
  currency = 'USD',
  options?: Intl.NumberFormatOptions
): string {
  if (value == null || value === '') return '';

  if (typeof value === 'string' && !DECIMAL_PATTERN.test(value.trim())) return '';
  const parsed = typeof value === 'number' ? value : Number.parseFloat(value);
  if (!Number.isFinite(parsed)) return '';

  const resolved: Intl.NumberFormatOptions = {
    style: 'currency',
    currency,
    ...resolveFractionDigits(options),
    ...options,
  };

  // An amount too small to render at this precision is shown as a bound, not as
  // zero. "$0.000000" for a real charge is the same lie as "$0.00" for a real
  // fraction of a cent: it says the thing was free. Only when the caller has not
  // overridden the precision, since a caller asking for 2dp is asking for money
  // rounded to cents and does not want "< $0.01" for every sub-cent row.
  //
  // The threshold is HALF the last displayable digit, because that is where the
  // formatter actually rounds to zero. Comparing against MONEY_EPSILON itself
  // claimed "< $0.000001" for values like 0.0000008, which round UP and would have
  // displayed correctly as $0.000001 — replacing a real figure with a bound is the
  // same class of misreport this branch exists to prevent, just in the other
  // direction.
  const usingDefaultPrecision =
    options?.maximumFractionDigits === undefined && options?.minimumFractionDigits === undefined;
  const roundsToZero = MONEY_EPSILON / 2;
  if (usingDefaultPrecision && parsed !== 0 && Math.abs(parsed) < roundsToZero) {
    const bound = formatMoney(MONEY_EPSILON, currency, resolved);
    // Sign preserved: a tiny credit is "> -$0.000001", not "< $0.000001".
    return parsed > 0 ? `< ${bound}` : `> -${bound}`;
  }

  // The original value, not `parsed`: a string keeps every digit it arrived with.
  return formatMoney(typeof value === 'number' ? value : value.trim(), currency, resolved);
}

/**
 * Fraction-digit bounds that cannot contradict a caller's partial override.
 *
 * `Intl` throws `RangeError` when the minimum exceeds the maximum, so defaulting
 * both to six and letting a caller set only `maximumFractionDigits: 2` produced
 * min 6 / max 2 — and the invalid-currency fallback reused the same bounds, so it
 * threw again and the error escaped a function whose contract is to degrade to a
 * plain string. A caller that pins one bound gets the other derived from it.
 */
function resolveFractionDigits(options?: Intl.NumberFormatOptions): Intl.NumberFormatOptions {
  const { minimumFractionDigits: min, maximumFractionDigits: max } = options ?? {};
  if (min === undefined && max === undefined) {
    return {
      minimumFractionDigits: MONEY_FRACTION_DIGITS,
      maximumFractionDigits: MONEY_FRACTION_DIGITS,
    };
  }
  if (max === undefined) {
    // Widen the maximum so a caller asking for at least `min` places is never
    // capped below what it asked for.
    return {
      minimumFractionDigits: min,
      maximumFractionDigits: Math.max(min!, MONEY_FRACTION_DIGITS),
    };
  }
  if (min === undefined) {
    return {
      minimumFractionDigits: Math.min(max, MONEY_FRACTION_DIGITS),
      maximumFractionDigits: max,
    };
  }
  return { minimumFractionDigits: min, maximumFractionDigits: max };
}

/**
 * Applies `Intl` currency formatting, degrading to a plain decimal + code.
 *
 * Takes `number | string`: a decimal string is handed to `Intl` untouched so every
 * digit survives, which parsing to a double does not guarantee.
 */
function formatMoney(
  amount: number | string,
  currency: string,
  resolved: Intl.NumberFormatOptions
): string {
  try {
    // Cast because the configured `lib` types `format` as number-only. ES2023
    // added the decimal-string form and every runtime this ships to implements it
    // (verified: '9007199254740993.000001' formats exactly, while the same value
    // parsed to a double formats as …994). Narrow and deliberate: passing the
    // string is the whole point of accepting one.
    return new Intl.NumberFormat(activeLocale(), resolved).format(amount as unknown as number);
  } catch {
    // Invalid currency code. Show the number and the code rather than nothing:
    // a missing figure is worse than an unstyled one.
    return `${new Intl.NumberFormat(activeLocale(), {
      minimumFractionDigits: resolved.minimumFractionDigits,
      maximumFractionDigits: resolved.maximumFractionDigits,
    }).format(amount as unknown as number)} ${currency}`;
  }
}

/** Thresholds for picking the largest sensible relative-time unit. */
const RELATIVE_UNITS: Array<{ unit: Intl.RelativeTimeFormatUnit; seconds: number }> = [
  { unit: 'year', seconds: 365 * 24 * 60 * 60 },
  { unit: 'month', seconds: 30 * 24 * 60 * 60 },
  { unit: 'week', seconds: 7 * 24 * 60 * 60 },
  { unit: 'day', seconds: 24 * 60 * 60 },
  { unit: 'hour', seconds: 60 * 60 },
  { unit: 'minute', seconds: 60 },
];

/**
 * Format a timestamp as a locale-aware relative time ("2 hours ago",
 * "il y a 2 heures", "yesterday"). Sub-minute differences render as the
 * locale's "now" phrasing. Returns an empty string for nullish/invalid input.
 */
export function formatRelativeTime(value: Date | string | number | null | undefined): string {
  const date = toDate(value);
  if (!date) return '';

  const rtf = new Intl.RelativeTimeFormat(activeLocale(), { numeric: 'auto' });
  const deltaSeconds = (date.getTime() - Date.now()) / 1000;
  const magnitude = Math.abs(deltaSeconds);

  for (const { unit, seconds } of RELATIVE_UNITS) {
    if (magnitude >= seconds) {
      return rtf.format(Math.trunc(deltaSeconds / seconds), unit);
    }
  }
  // Sub-minute: "now" / "à l'instant" via numeric:'auto' second formatting.
  return rtf.format(0, 'second');
}

/**
 * Format a duration in seconds as a compact, localised, two-unit string.
 *
 * Two units rather than one, because one loses the thing an operator is reading the
 * number for. A single-unit formatter renders 90 minutes as "2h" — rounding *up*,
 * past the point where somebody would escalate — and renders 61 seconds and 119
 * seconds identically. `1h 30m` says what a backlog actually is.
 *
 * Units come from `Intl.NumberFormat`'s `unit` style, so they are translated and
 * correctly abbreviated per locale rather than being hardcoded English letters.
 *
 * Returns an empty string for nullish/non-finite input — deliberately distinct from
 * `"0s"`, since "we could not read this" and "this is empty" are different facts.
 */
export function formatDuration(
  seconds: number | null | undefined,
  options: { maxUnits?: number } = {}
): string {
  if (seconds == null || !Number.isFinite(seconds)) return '';
  const maxUnits = options.maxUnits ?? 2;
  const total = Math.max(0, Math.round(seconds));

  const parts: Array<{ unit: 'day' | 'hour' | 'minute' | 'second'; value: number }> = [
    { unit: 'day', value: Math.floor(total / 86400) },
    { unit: 'hour', value: Math.floor((total % 86400) / 3600) },
    { unit: 'minute', value: Math.floor((total % 3600) / 60) },
    { unit: 'second', value: total % 60 },
  ];

  const significant = parts.filter((part) => part.value > 0).slice(0, maxUnits);
  // Zero is a real answer, not an absent one.
  if (significant.length === 0) significant.push({ unit: 'second', value: 0 });

  return significant
    .map(({ unit, value }) =>
      new Intl.NumberFormat(activeLocale(), {
        style: 'unit',
        unit,
        unitDisplay: 'narrow',
        maximumFractionDigits: 0,
      }).format(value)
    )
    .join(' ');
}

/**
 * Format a millisecond duration for a chart axis or a latency readout.
 *
 * Sub-second values stay in milliseconds because that is the resolution the reader
 * cares about there; anything longer rolls over to seconds, where three significant
 * digits is plenty. Both go through `Intl` so the decimal separator is the locale's.
 */
export function formatMilliseconds(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return '';
  if (Math.abs(ms) < 1000) {
    return new Intl.NumberFormat(activeLocale(), {
      style: 'unit',
      unit: 'millisecond',
      unitDisplay: 'narrow',
      maximumFractionDigits: 0,
    }).format(ms);
  }
  return new Intl.NumberFormat(activeLocale(), {
    style: 'unit',
    unit: 'second',
    unitDisplay: 'narrow',
    maximumFractionDigits: 1,
  }).format(ms / 1000);
}

/**
 * Format how long something took, from milliseconds, at whatever resolution the
 * length deserves: `450ms`, `3.3s`, `1m 5s`, `2h 4m`.
 *
 * One function for every "this step / this run took" readout. The pipeline views
 * had four of their own — `3.3s`, `1:05`, `1m 5s` and a bare `65s` — so the same
 * step read differently on the run page, the canvas and the test panel. Under a
 * minute it defers to {@link formatMilliseconds} (sub-second precision is what a
 * reader compares there); from a minute up it defers to {@link formatDuration},
 * whose two units keep `1m 5s` from rounding to `1m`.
 *
 * Returns an empty string for nullish/non-finite input, like its two delegates.
 */
export function formatElapsed(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return '';
  if (Math.abs(ms) < 60_000) return formatMilliseconds(ms);
  return formatDuration(ms / 1000);
}

/**
 * Milliseconds → a timecode: `mm:ss`, widening to `h:mm:ss` past the hour.
 *
 * Deliberately NOT locale-formatted, unlike everything else in this module: a timecode
 * is a position on a timeline, and `1:05:00` has to read the same way to everyone
 * comparing it against a player's own readout.
 *
 * Truncates rather than rounds, because this labels an IN/OUT POINT. A cue that starts
 * at 5948 ms starts during second 5, and rounding it up to `00:06` would name a moment
 * a viewer has to scrub backwards to find.
 *
 * (`fmtMs` in the asset-detail segment panel rounds instead. It labels transcript rows
 * for reading rather than seeking, and its rounding is asserted by its own tests, so it
 * is left alone rather than quietly changed from here.)
 */
export function formatTimecode(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return '00:00';
  const totalSeconds = Math.floor(ms / 1000);
  const hours = Math.floor(totalSeconds / 3600);
  const mm = String(Math.floor((totalSeconds % 3600) / 60)).padStart(2, '0');
  const ss = String(totalSeconds % 60).padStart(2, '0');
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

/**
 * Format a count compactly once it stops being scannable digit by digit.
 *
 * Below the threshold the exact number is what matters — "47 failed messages" is
 * actionable and "47" is short enough to read. Above it, precision is noise on a
 * dashboard: an operator seeing a backlog needs the magnitude, and `1.2M` conveys it
 * where `1204837` has to be counted. Grouping separators are the locale's either way.
 */
export function formatCompactNumber(
  value: number | null | undefined,
  options: { threshold?: number } = {}
): string {
  if (value == null || !Number.isFinite(value)) return '';
  const threshold = options.threshold ?? 10_000;
  if (Math.abs(value) < threshold) return formatNumber(value);
  return new Intl.NumberFormat(activeLocale(), {
    notation: 'compact',
    maximumFractionDigits: 1,
  }).format(value);
}

/**
 * The user's IANA time zone, or an empty string when the runtime will not say.
 *
 * Exposed so a surface rendering absolute times can label which zone they are in.
 * That matters wherever the UI sits next to something pinned to UTC — the AWS
 * console deep links do exactly that, and an operator who reads 14:02 here and lands
 * on a UTC axis there has no way to know the numbers moved.
 */
export function resolvedTimeZone(): string {
  return preferredTimeZone() ?? deviceTimeZone();
}
