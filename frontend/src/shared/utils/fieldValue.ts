/**
 * Display formatting for arbitrary metadata field values.
 *
 * Metadata reaching the UI is loosely typed — `Record<string, unknown>` maps from
 * a probe, a pipeline, or a namespace mirror — so the component rendering it has
 * no schema to format against and historically fell back to `String(value)`.
 * That prints a bitrate as `8000000`, a byte count as `612000000`, a boolean as
 * `true`, and a timestamp as a raw ISO string.
 *
 * This module infers presentation from the field NAME plus the value's runtime
 * type, so every surface showing untyped field values formats them the same way.
 * Where a component does know the type of a field, prefer an explicit formatter
 * (`MetadataField`'s `type` prop, `formatDuration`, …) — inference is for the
 * untyped case, not a replacement for knowing.
 *
 * The media-unit primitives live here rather than in `format.ts` because they
 * are deliberately NOT locale-formatted: `Mbps`, `kHz` and binary byte units are
 * read as technical notation, and a French decimal comma in `5.2 Mbps` would
 * make it diverge from the probe output an operator is comparing against.
 *
 * That is a decision, not an oversight, and it has one known cost: French
 * convention would write byte units as `Mo`/`Go` (megaoctet), not `MB`/`GB`.
 * Localising them is a deliberate, app-wide change — `formatFileSize` has been
 * English-only since it was written and is used by uploads, the players and the
 * asset detail panels — so it belongs in its own change with the FR unit set
 * decided once, not smuggled in behind a spec grid. Field LABELS are likewise
 * untranslated because they are dynamic probe keys (`codec`, `bitrate`) with no
 * translation to look up; the one label here that is prose rather than a wire
 * key, `Size`, is supplied by the calling component from i18n.
 *
 * Boolean text IS translated, via the `i18n` singleton rather than the `useI18n`
 * hook — the repo's established pattern for a non-component module (see
 * `features/asset-detail/utils/metadata-formatters.ts`).
 */

import i18n from '@/i18n/i18n';
import { formatDate, formatDateTime, formatDuration, formatMilliseconds } from './format';

// Media-unit primitives

/** Byte units, binary (1 KB = 1024 B). */
const BYTE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'] as const;

/**
 * Format a byte count with binary units: `300 B`, `583.65 MB`, `1.2 GB`.
 *
 * Up to two decimals with trailing zeros stripped, so a round number reads as
 * `1 GB` rather than `1.00 GB`.
 *
 * A negative count is formatted as a signed magnitude (`-1 KB`). It should not
 * occur, but `Math.log` of a negative is NaN, which used to render the unit-less
 * `NaN undefined` — a corrupt size is worth surfacing as a number with a minus
 * in front of it, not as a broken string. A fractional count under one byte is
 * clamped to `B` for the same reason: its log is negative, which indexed the unit
 * list out of bounds and scaled the value UP by a negative power (`0.5` came out
 * as `512 undefined`).
 */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes)) return '';
  if (bytes === 0) return '0 B';

  const magnitude = Math.abs(bytes);
  const sign = bytes < 0 ? '-' : '';
  const k = 1024;
  // Clamped at BOTH ends: the upper bound stops a petabyte-plus value running off
  // the unit list, the lower bound stops a sub-byte value indexing behind it.
  const unitIndex = Math.min(
    Math.max(Math.floor(Math.log(magnitude) / Math.log(k)), 0),
    BYTE_UNITS.length - 1
  );
  const size = magnitude / Math.pow(k, unitIndex);
  const formatted = size.toFixed(2).replace(/\.?0+$/, '');

  return `${sign}${formatted} ${BYTE_UNITS[unitIndex]}`;
}

/** Format bits-per-second as `5.2 Mbps` / `320 kbps`. */
export function formatBitrate(bps: number): string {
  if (!Number.isFinite(bps)) return '';
  if (bps >= 1_000_000) return `${(bps / 1_000_000).toFixed(1)} Mbps`;
  return `${Math.round(bps / 1_000)} kbps`;
}

/** Format hertz as `48 kHz` / `44.1 kHz`. */
export function formatSampleRate(hz: number): string {
  if (!Number.isFinite(hz)) return '';
  const khz = hz / 1000;
  return `${khz % 1 === 0 ? khz : khz.toFixed(1)} kHz`;
}

// Key classification

/**
 * Strip a key to comparable letters+digits: `size_bytes` → `sizebytes`,
 * `sampleRate` → `samplerate`. Lets one classifier cover snake_case, camelCase,
 * kebab-case and spaced keys without three sets of patterns.
 */
function normalizeKey(key: string): string {
  return key.replace(/[^a-zA-Z0-9]+/g, '').toLowerCase();
}

/** A complete decimal number, with nothing else attached. */
const NUMERIC_RE = /^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i;

/** `2026-08-17`, optionally with a time and offset. */
const ISO_DATE_RE =
  /^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?\s?(Z|[+-]\d{2}:?\d{2})?)?$/;

/** Date-only, so it renders without a spurious 00:00. */
const DATE_ONLY_RE = /^\d{4}-\d{2}-\d{2}$/;

/**
 * Millisecond suffix as a WORD, not as trailing letters: `duration_ms` and
 * `latency-ms` qualify, `rms` does not.
 */
const MS_KEY_RE = /(^|[_\-\s])ms$|milliseconds?$/i;

/**
 * The camelCase form, matched case-SENSITIVELY: `latencyMs` and `elapsedMs`
 * qualify because the capital M is the word boundary. Deliberately separate from
 * {@link MS_KEY_RE} — folding it in under `/i` would make `rms` match.
 */
const MS_CAMEL_KEY_RE = /[a-z0-9]Ms$/;

/** True when a field name marks its value as a millisecond count. */
function isMillisecondKey(key: string): boolean {
  return MS_KEY_RE.test(key) || MS_CAMEL_KEY_RE.test(key);
}

type NumericKind =
  | 'bytes'
  | 'bitrate'
  | 'kilobitrate'
  | 'sampleRate'
  | 'frameRate'
  | 'seconds'
  | 'milliseconds'
  | 'bare'
  | 'grouped';

/**
 * What kind of number a field name implies.
 *
 * `bare` means "an integer the reader compares digit for digit" — pixel
 * dimensions, years, versions, ports. Grouping separators actively hurt there: a
 * frame height reads as `1080`, and `1,080` invites a double-take about whether
 * it is the same number as the `1080` in the probe output.
 */
function numericKind(key: string | undefined): NumericKind {
  if (!key) return 'grouped';
  const k = normalizeKey(key);

  if (k.endsWith('bytes') || k === 'size' || k === 'filesize' || k === 'contentlength') {
    return 'bytes';
  }
  // A self-describing kbps field already carries kilobits, so do not divide it
  // by 1,000 as though it were bits-per-second (`8000` means 8 Mbps).
  if (k.endsWith('kbps') || k.endsWith('kilobitspersecond')) return 'kilobitrate';
  if (k.includes('bitrate') || k === 'bps') return 'bitrate';
  if (k.includes('samplerate')) return 'sampleRate';
  if (k.includes('framerate') || k === 'fps') return 'frameRate';
  if (isMillisecondKey(key)) return 'milliseconds';
  if (k === 'duration' || k === 'runtime' || k.endsWith('seconds') || k.endsWith('sec')) {
    return 'seconds';
  }
  if (
    k === 'year' ||
    k.endsWith('year') ||
    k === 'version' ||
    k === 'revision' ||
    k === 'port' ||
    k === 'x' ||
    k === 'y' ||
    k.endsWith('width') ||
    k.endsWith('height')
  ) {
    return 'bare';
  }
  return 'grouped';
}

/**
 * True for fields whose value is an opaque token rather than a quantity, so a
 * digits-only one is never regrouped or re-based.
 *
 * Matched on the key's TAIL (`assetId`, `run_id`, `uuid`) rather than as a
 * substring, because `video` and `width` both contain "id"/"dt" fragments that a
 * looser test would catch.
 */
function isOpaqueKey(key: string | undefined): boolean {
  if (!key) return false;
  const k = normalizeKey(key);
  return (
    k === 'id' ||
    k.endsWith('id') ||
    k.endsWith('ids') ||
    k.endsWith('hash') ||
    k.endsWith('checksum') ||
    k.endsWith('etag') ||
    k.endsWith('arn') ||
    k.endsWith('code')
  );
}

/** Localised number with the active locale's grouping separators. */
function grouped(value: number): string {
  return new Intl.NumberFormat(i18n?.language || 'en', { maximumFractionDigits: 3 }).format(value);
}

// Public API

/**
 * Turn a raw field key into a display label: `sample_rate` → `Sample Rate`,
 * `videoCodec` → `Video Codec`.
 */
export function humanizeFieldLabel(key: string): string {
  return key
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_\-.]+/g, ' ')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

/**
 * The number this value represents, or null when it is not a quantity.
 *
 * Exported because callers that special-case a field's LABEL need to agree with
 * how the value was actually rendered. `specEntries` shortens `size_bytes` to
 * `Size` only when a size is what came out, and re-deriving "is this numeric?"
 * on its side is exactly the drift this module exists to prevent.
 *
 * Two guards on the string form: an opaque key is a token that happens to be
 * digits, and a leading zero is significant (`"00123"`, `"0755"`) — reading
 * either as a number would alter the value the operator sees.
 */
export function coerceFieldNumber(value: unknown, key?: string): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string') return null;

  const trimmed = value.trim();
  if (trimmed === '' || !NUMERIC_RE.test(trimmed)) return null;
  // The sign is optional in the padding check: `"-0042"` is as padded as
  // `"0042"`, and reading it as -42 would drop the padding the writer meant.
  if (isOpaqueKey(key) || /^[+-]?0\d/.test(trimmed)) return null;

  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Format a single numeric field value according to what its key implies.
 * Exported for callers that already know the value is a number.
 */
export function formatFieldNumber(value: number, key?: string): string {
  if (!Number.isFinite(value)) return '';
  switch (numericKind(key)) {
    case 'bytes':
      return formatBytes(value);
    case 'bitrate':
      return formatBitrate(value);
    case 'kilobitrate':
      return formatBitrate(value * 1000);
    case 'sampleRate':
      return formatSampleRate(value);
    case 'frameRate':
      // Trailing zeros stripped so 30 stays `30 fps` while 29.97 keeps its detail.
      return `${Number(value.toFixed(3))} fps`;
    case 'seconds':
      return formatDuration(value);
    case 'milliseconds':
      return formatMilliseconds(value);
    case 'bare':
      return String(value);
    case 'grouped':
    default:
      return grouped(value);
  }
}

/**
 * Format any field value for display.
 *
 * Returns an empty string for absent values — deliberately, rather than a dash:
 * "absent" and "the placeholder this surface uses for absent" are different
 * decisions, and the caller owns the second one (`formatFieldValue(v) || '—'`).
 *
 * @param value Anything a loosely-typed metadata map can hold.
 * @param key   The field's name. Optional, but it is what selects units —
 *   without it numbers only get grouping separators.
 */
export function formatFieldValue(value: unknown, key?: string): string {
  if (value == null) return '';

  if (typeof value === 'boolean') {
    return String(i18n.t(value ? 'common:LABELS.YES' : 'common:LABELS.NO'));
  }

  if (typeof value === 'number') return formatFieldNumber(value, key);

  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed === '') return '';

    // An opaque key means "this is a token, show it as written" — so it returns
    // before any inference, date detection included. A `batch_code` of
    // `"2026-08-17"` is an identifier that happens to look like a date, and
    // rewriting it as `Aug 17, 2026` would change the string being quoted.
    if (isOpaqueKey(key)) return trimmed;

    if (ISO_DATE_RE.test(trimmed)) {
      return DATE_ONLY_RE.test(trimmed) ? formatDate(trimmed) : formatDateTime(trimmed);
    }

    // Backends routinely stringify numbers (DynamoDB `N`, Decimal → JSON), so a
    // numeric string is formatted like the number it is — see
    // `coerceFieldNumber` for the guards that keep tokens and padded values out.
    const asNumber = coerceFieldNumber(trimmed, key);
    if (asNumber !== null) return formatFieldNumber(asNumber, key);

    return trimmed;
  }

  if (Array.isArray(value)) {
    // Formatted element-wise under the same key, so `[1024, 2048]` on a
    // `*_bytes` field reads as `1 KB, 2 KB` rather than as raw integers.
    return value
      .map((entry) => formatFieldValue(entry, key))
      .filter((entry) => entry !== '')
      .join(', ');
  }

  // An object with nothing in it carries no value: show it as empty ("—" upstream),
  // not as the literal "{}" an empty EXIF block used to print.
  if (typeof value === 'object' && Object.keys(value as object).length === 0) return '';

  try {
    return JSON.stringify(value) ?? '';
  } catch {
    return String(value);
  }
}
