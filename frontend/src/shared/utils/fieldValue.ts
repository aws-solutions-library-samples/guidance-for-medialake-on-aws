/**
 * Display formatting for metadata field values, keyed on the catalog type and unit.
 *
 * Metadata reaching the UI is loosely typed (`Record<string, unknown>` maps from a probe, a
 * pipeline or a namespace mirror). A field that a block governs has a catalog type and, for a
 * number, a unit; those two things, and nothing about the field's NAME, choose the
 * presentation: `8000000` on a `bps` field reads `8 Mbps`, a `bytes` field reads `583.65 MB`.
 * A value with no governed field is shown by its runtime type only (booleans as Yes or No,
 * numbers grouped, text as written). There is no guess from a key or from the shape of a string.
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
 * decided once.
 *
 * Boolean text IS translated, via the `i18n` singleton rather than the `useI18n`
 * hook — the repo's established pattern for a non-component module (see
 * `features/asset-detail/utils/metadata-formatters.ts`).
 */

import i18n from '@/i18n/i18n';
import { FIELD_UNITS, type FieldUnit } from '@/features/schema/jobs';
import { pickLocalized } from './localizedName';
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

// Type and unit

/** A complete decimal number, with nothing else attached. */
const NUMERIC_RE = /^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i;

/** `2026-08-17`, optionally with a time and offset. */
const ISO_DATE_RE =
  /^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?\s?(Z|[+-]\d{2}:?\d{2})?)?$/;

/** Date-only, so it renders without a spurious 00:00. */
const DATE_ONLY_RE = /^\d{4}-\d{2}-\d{2}$/;

/**
 * What the catalog says about a field: its type and, for a number, its unit. This is the whole
 * input to formatting. A value with no governed field has no format.
 */
export interface FieldFormat {
  type?: string;
  unit?: FieldUnit | null;
  /**
   * An enum field's names for its values: stored value to locale to text. A value is drawn by
   * its name in the user's language, else English, else as stored.
   */
  valueNames?: Readonly<Record<string, Readonly<Record<string, string>>>>;
  /**
   * A list of objects' item keys, in order, from the catalog: one item is drawn as those
   * keys' values joined by ` · ` (`Anna Wong · Chief U.S. Economist`).
   */
  itemLabel?: readonly string[];
}

/** One object item drawn by its catalog `itemLabel` keys; empty when none of them is set. */
export function formatItemLabel(item: unknown, keys: readonly string[]): string {
  if (!item || typeof item !== 'object' || Array.isArray(item)) return '';
  const record = item as Record<string, unknown>;
  return keys
    .map((key) => record[key])
    .filter((part): part is string | number => typeof part === 'string' || typeof part === 'number')
    .map((part) => String(part).trim())
    .filter(Boolean)
    .join(' · ');
}

/** A set of formats by field name: a block's `Map`, or a read's plain object. */
export type FormatSource =
  ReadonlyMap<string, FieldFormat> | Readonly<Record<string, FieldFormat>> | null | undefined;

/**
 * The one lookup every screen uses to find a key's format: the first source that declares the
 * key answers, so a caller lists its sources from most to least specific (a rendition's own
 * `technicalFormats`, then the `technical.*` blocks). A key no source declares has no format and
 * is drawn by its runtime type. A unit outside the closed set is read as no unit.
 */
export function formatOfKey(key: string, ...sources: FormatSource[]): FieldFormat | undefined {
  for (const source of sources) {
    if (!source) continue;
    const format =
      typeof (source as ReadonlyMap<string, FieldFormat>).get === 'function'
        ? (source as ReadonlyMap<string, FieldFormat>).get(key)
        : (source as Readonly<Record<string, FieldFormat>>)[key];
    if (!format || typeof format !== 'object') continue;
    const unit = format.unit && FIELD_UNITS.includes(format.unit) ? format.unit : null;
    return { ...format, unit };
  }
  return undefined;
}

/** Localised number with the active locale's grouping separators. */
function grouped(value: number): string {
  return new Intl.NumberFormat(i18n?.language || 'en', { maximumFractionDigits: 3 }).format(value);
}

// Public API

/**
 * Turn a raw field key into a display label: `sample_rate` → `Sample Rate`,
 * `videoCodec` → `Video Codec`. A transform of any key, not a list of names.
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
 * A leading zero on the string form is significant (`"00123"`, `"0755"`), so it is never read
 * as a number: doing so would alter the value the operator sees. Whether a string may be read
 * as a number at all is the caller's decision, made from the field's catalog type.
 */
export function coerceFieldNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string') return null;

  const trimmed = value.trim();
  if (trimmed === '' || !NUMERIC_RE.test(trimmed)) return null;
  // The sign is optional in the padding check: `"-0042"` is as padded as
  // `"0042"`, and reading it as -42 would drop the padding the writer meant.
  if (/^[+-]?0\d/.test(trimmed)) return null;

  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Format a number by the unit of its catalog field. No unit gets grouping separators.
 */
export function formatFieldNumber(value: number, unit?: FieldUnit | null): string {
  if (!Number.isFinite(value)) return '';
  switch (unit) {
    case 'bytes':
      return formatBytes(value);
    case 'bps':
      return formatBitrate(value);
    case 'kbps':
      // A kbps field already carries kilobits: `8000` means 8 Mbps.
      return formatBitrate(value * 1000);
    case 'Hz':
      return formatSampleRate(value);
    case 'fps':
      // Trailing zeros stripped so 30 stays `30 fps` while 29.97 keeps its detail.
      return `${Number(value.toFixed(3))} fps`;
    case 'seconds':
      return formatDuration(value);
    case 'ms':
      return formatMilliseconds(value);
    case 'px':
    case 'plain':
      // An integer the reader compares digit for digit: grouping would invite a double-take.
      return String(value);
    case 'LUFS':
    default:
      return grouped(value);
  }
}

const NUMBER_TYPES: readonly string[] = ['number', 'integer'];

/** A typed `date` or `datetime` string is drawn by its type; a string not date-shaped as written. */
function formatTypedDate(text: string, type: string): string {
  if (!ISO_DATE_RE.test(text)) return text;
  if (type === 'date' || DATE_ONLY_RE.test(text)) {
    return DATE_ONLY_RE.test(text) ? formatDate(text) : formatDateTime(text);
  }
  return formatDateTime(text);
}

/**
 * Format any field value for display.
 *
 * Returns an empty string for absent values — deliberately, rather than a dash:
 * "absent" and "the placeholder this surface uses for absent" are different
 * decisions, and the caller owns the second one (`formatFieldValue(v) || '—'`).
 *
 * @param value Anything a loosely-typed metadata map can hold.
 * @param format The field's catalog type and unit. Without one the value is shown by its
 *   runtime type only. A string is never read as a number or a date unless the catalog says
 *   the field is one.
 */
export function formatFieldValue(value: unknown, format?: FieldFormat): string {
  if (value == null) return '';

  if (typeof value === 'boolean') {
    return String(i18n.t(value ? 'common:LABELS.YES' : 'common:LABELS.NO'));
  }

  if (typeof value === 'number') return formatFieldNumber(value, format?.unit);

  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed === '') return '';
    const type = format?.type;
    // Backends routinely stringify numbers (DynamoDB `N`, Decimal -> JSON), so a numeric string
    // of a number field is formatted like the number it is; `coerceFieldNumber` keeps a padded
    // value out. A `string` field stays a string whatever it looks like.
    if (type && NUMBER_TYPES.includes(type)) {
      const asNumber = coerceFieldNumber(trimmed);
      if (asNumber !== null) return formatFieldNumber(asNumber, format?.unit);
    }
    if (type === 'date' || type === 'datetime') return formatTypedDate(trimmed, type);
    if (type === 'enum' && format?.valueNames?.[trimmed]) {
      return pickLocalized(format.valueNames[trimmed], i18n?.language, trimmed);
    }
    return trimmed;
  }

  if (Array.isArray(value)) {
    // Each item by the field's unit, so `[1024, 2048]` on a `bytes` field reads `1 KB, 2 KB`.
    const item: FieldFormat | undefined = format?.unit ? { unit: format.unit } : undefined;
    return value
      .map((entry) => formatFieldValue(entry, item))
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
