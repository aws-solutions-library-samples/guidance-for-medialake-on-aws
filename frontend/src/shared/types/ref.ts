/**
 * The platform reference: an asset, an entity, or an asset segment.
 *
 * An **asset segment** is *which part of an asset*: an asset id plus an `Extent` — a time
 * range, a time point, a page range or a region. It is an identity and carries no metadata,
 * no namespace, no block, no row id and no version; those are *provenance* and travel beside
 * the reference (`SubjectInput`), never inside it.
 *
 * Contract: `contracts/events/common.defs.schema.json#/$defs/ref`. This module is held
 * byte-identical to `shared_utilities.refs` (Python) by
 * `contracts/events/fixtures/ref-key.golden.json`, which both suites assert.
 *
 * ## Canonical key
 *
 * `refKey` is the ONE string identity a reference has — the dedupe key in the bin, the sort
 * key of a collection item, the React key of a card. Two surfaces that select the same part
 * of the same asset must produce the same key, so it is computed with **exact rational
 * arithmetic on BigInt**, never with floating point:
 *
 * - a time is `value / rate`, each read as the EXACT decimal the JSON carried (`29.97` is
 *   2997/100, not 30000/1001), converted to integer microseconds with round-half-to-even on
 *   the exact rational;
 * - a range's end is `start + duration` summed as rationals *before* rounding;
 * - a region's coordinates are integer millionths of the content rect, same rounding.
 *
 * `Number#toString()` yields the shortest decimal that round-trips the double, which is the
 * decimal the JSON author wrote; Python's `repr(float)` yields the same string. That is what
 * lets both languages read the same rational from the same JSON text.
 *
 * Equality is exact. A search moment's boundaries depend on the search profile's merge
 * policy, so the same underlying moment selected under two profiles is two keys.
 */

import { z } from 'zod';

// ---------------------------------------------------------------------------
// Exact rationals on BigInt
// ---------------------------------------------------------------------------

interface Rational {
  num: bigint;
  den: bigint; // always > 0
}

const MICROSECONDS_PER_SECOND = 1_000_000n;
const REGION_SCALE = 1_000_000n;

function gcd(a: bigint, b: bigint): bigint {
  let x = a < 0n ? -a : a;
  let y = b < 0n ? -b : b;
  while (y !== 0n) [x, y] = [y, x % y];
  return x;
}

function normalise(num: bigint, den: bigint): Rational {
  if (den === 0n) throw new RefError('rational with zero denominator');
  if (den < 0n) [num, den] = [-num, -den];
  const g = gcd(num, den);
  return g > 1n ? { num: num / g, den: den / g } : { num, den };
}

/**
 * The exact decimal a JSON number denotes, as a rational.
 *
 * `String(n)` is the shortest round-trip decimal (ECMA-262 Number::toString), possibly in
 * exponent form (`1e-7`, `1.5e+21`); both forms are parsed exactly.
 */
export function exactRational(n: number): Rational {
  if (typeof n !== 'number' || !Number.isFinite(n)) {
    throw new RefError('a time or coordinate must be a finite number');
  }
  const text = String(n);
  const match = /^(-?)(\d+)(?:\.(\d+))?(?:e([+-]?\d+))?$/i.exec(text);
  if (!match) throw new RefError(`cannot read number ${text}`);
  const [, sign, intPart, fracPart = '', expPart = '0'] = match;
  const digits = BigInt(intPart + fracPart);
  const scale = fracPart.length - Number(expPart);
  const signed = sign === '-' ? -digits : digits;
  return scale >= 0
    ? normalise(signed, 10n ** BigInt(scale))
    : normalise(signed * 10n ** BigInt(-scale), 1n);
}

function add(a: Rational, b: Rational): Rational {
  return normalise(a.num * b.den + b.num * a.den, a.den * b.den);
}

function divide(a: Rational, b: Rational): Rational {
  if (b.num === 0n) throw new RefError('division by zero');
  return normalise(a.num * b.den, a.den * b.num);
}

function multiplyInt(a: Rational, k: bigint): Rational {
  return normalise(a.num * k, a.den);
}

function compare(a: Rational, b: Rational): number {
  const left = a.num * b.den;
  const right = b.num * a.den;
  return left < right ? -1 : left > right ? 1 : 0;
}

const ZERO: Rational = { num: 0n, den: 1n };
const ONE: Rational = { num: 1n, den: 1n };

/** Round-half-to-even on an exact rational (Python's `round()` on a `Fraction`). */
export function roundHalfEven(r: Rational): bigint {
  // floor division for possibly-negative numerators
  let q = r.num / r.den;
  let rem = r.num % r.den;
  if (rem < 0n) {
    q -= 1n;
    rem += r.den;
  }
  const twice = rem * 2n;
  if (twice > r.den) return q + 1n;
  if (twice < r.den) return q;
  return q % 2n === 0n ? q : q + 1n;
}

// ---------------------------------------------------------------------------
// Shapes
// ---------------------------------------------------------------------------

export class RefError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'RefError';
  }
}

const finiteNumber = z.number().finite();

export const RationalTimeSchema = z
  .object({ value: finiteNumber, rate: finiteNumber })
  .strict()
  .refine((t) => compare(exactRational(t.rate), ZERO) > 0, { message: 'rate must be > 0' });
export type RationalTime = z.infer<typeof RationalTimeSchema>;

export function rationalSeconds(t: RationalTime): Rational {
  return divide(exactRational(t.value), exactRational(t.rate));
}

/** Exact microseconds, round-half-to-even. */
export function rationalToMicroseconds(t: RationalTime): bigint {
  return roundHalfEven(multiplyInt(rationalSeconds(t), MICROSECONDS_PER_SECOND));
}

export const TimeRangeSchema = z
  .object({ start_time: RationalTimeSchema, duration: RationalTimeSchema })
  .strict()
  .refine((r) => compare(rationalSeconds(r.start_time), ZERO) >= 0, {
    message: 'start_time must be >= 0',
  })
  .refine((r) => compare(rationalSeconds(r.duration), ZERO) > 0, {
    message: 'duration must be > 0; express an instant as a time_point',
  });
export type TimeRange = z.infer<typeof TimeRangeSchema>;

/** `[startUs, endUs]` with the end summed as rationals before rounding. */
export function timeRangeMicroseconds(r: TimeRange): [bigint, bigint] {
  const start = rationalSeconds(r.start_time);
  const end = add(start, rationalSeconds(r.duration));
  return [
    roundHalfEven(multiplyInt(start, MICROSECONDS_PER_SECOND)),
    roundHalfEven(multiplyInt(end, MICROSECONDS_PER_SECOND)),
  ];
}

export const RegionBoxSchema = z
  .object({ x: finiteNumber, y: finiteNumber, width: finiteNumber, height: finiteNumber })
  .strict()
  .refine(
    (b) => {
      const [x, y, w, h] = [b.x, b.y, b.width, b.height].map(exactRational);
      const inUnit = (v: Rational) => compare(v, ZERO) >= 0 && compare(v, ONE) <= 0;
      return (
        inUnit(x) &&
        inUnit(y) &&
        compare(w, ZERO) > 0 &&
        compare(w, ONE) <= 0 &&
        compare(h, ZERO) > 0 &&
        compare(h, ONE) <= 0 &&
        compare(add(x, w), ONE) <= 0 &&
        compare(add(y, h), ONE) <= 0
      );
    },
    { message: 'region box must lie inside the 0-1 content rect with positive size' }
  );
export type RegionBox = z.infer<typeof RegionBoxSchema>;

export const TimeRangeExtentSchema = z
  .object({ kind: z.literal('time_range'), timeRange: TimeRangeSchema })
  .strict();
export const TimePointExtentSchema = z
  .object({ kind: z.literal('time_point'), time: RationalTimeSchema })
  .strict()
  .refine((e) => compare(rationalSeconds(e.time), ZERO) >= 0, {
    message: 'time_point must be >= 0',
  });
export const PageRangeExtentSchema = z
  .object({
    kind: z.literal('page_range'),
    pageStart: z.number().int().min(1),
    pageEnd: z.number().int().min(1),
  })
  .strict()
  .refine((e) => e.pageEnd >= e.pageStart, { message: 'pageEnd must be >= pageStart' });
export const RegionExtentSchema = z
  .object({
    kind: z.literal('region'),
    box: RegionBoxSchema,
    frameTime: RationalTimeSchema.optional(),
  })
  .strict()
  .refine((e) => !e.frameTime || compare(rationalSeconds(e.frameTime), ZERO) >= 0, {
    message: 'frameTime must be >= 0',
  });

export const ExtentSchema = z.discriminatedUnion('kind', [
  TimeRangeExtentSchema,
  TimePointExtentSchema,
  PageRangeExtentSchema,
  RegionExtentSchema,
]);
export type Extent = z.infer<typeof ExtentSchema>;
export type TimeRangeExtent = z.infer<typeof TimeRangeExtentSchema>;
export type TimePointExtent = z.infer<typeof TimePointExtentSchema>;
export type PageRangeExtent = z.infer<typeof PageRangeExtentSchema>;
export type RegionExtent = z.infer<typeof RegionExtentSchema>;

const nonEmpty = z.string().min(1);

export const AssetRefSchema = z.object({ kind: z.literal('asset'), assetId: nonEmpty }).strict();
export const EntityRefSchema = z.object({ kind: z.literal('entity'), entityId: nonEmpty }).strict();
export const AssetSegmentRefSchema = z
  .object({ kind: z.literal('asset_segment'), assetId: nonEmpty, extent: ExtentSchema })
  .strict();

export const RefSchema = z.discriminatedUnion('kind', [
  AssetRefSchema,
  EntityRefSchema,
  AssetSegmentRefSchema,
]);
export type Ref = z.infer<typeof RefSchema>;
export type AssetRef = z.infer<typeof AssetRefSchema>;
export type EntityRef = z.infer<typeof EntityRefSchema>;
export type AssetSegmentRef = z.infer<typeof AssetSegmentRefSchema>;

/**
 * Keys a reference must NOT carry. Provenance is not identity: a ref naming a namespace,
 * block, row or version would make two references to one place unequal. Checked before the
 * schema so the message names the actual mistake rather than "unrecognized key".
 */
const FORBIDDEN_REF_KEYS = new Set([
  'namespace',
  'blockId',
  'block_id',
  'rowId',
  'row_id',
  'segmentId',
  'segment_id',
  'version',
]);

/** Parse and validate a reference from its wire form; throws `RefError`. */
export function parseRef(raw: unknown): Ref {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    throw new RefError('a ref must be an object');
  }
  const smuggled = Object.keys(raw)
    .filter((k) => FORBIDDEN_REF_KEYS.has(k))
    .sort();
  if (smuggled.length > 0) {
    throw new RefError(
      `a ref carries ${smuggled.join(', ')} — provenance is not identity; ` +
        'put lane rows in `provenance` beside the ref'
    );
  }
  const result = RefSchema.safeParse(raw);
  if (!result.success) throw new RefError(result.error.message);
  return result.data;
}

/** The asset a reference belongs to, or `undefined` for an entity. */
export function owningAssetId(ref: Ref): string | undefined {
  return ref.kind === 'entity' ? undefined : ref.assetId;
}

// ---------------------------------------------------------------------------
// Canonical key
// ---------------------------------------------------------------------------

const US_WIDTH = 16;
const PAGE_WIDTH = 6;
const REGION_WIDTH = 7;

function pad(value: bigint | number, width: number): string {
  return String(value).padStart(width, '0');
}

function regionCoordinate(n: number): string {
  return pad(roundHalfEven(multiplyInt(exactRational(n), REGION_SCALE)), REGION_WIDTH);
}

/** The canonical, sortable identity string. See the module docstring for the rules. */
export function refKey(ref: Ref): string {
  switch (ref.kind) {
    case 'asset':
      return `ASSET#${ref.assetId}`;
    case 'entity':
      return `ENTITY#${ref.entityId}`;
    case 'asset_segment': {
      const prefix = `ASEG#${ref.assetId}`;
      const extent = ref.extent;
      switch (extent.kind) {
        case 'time_range': {
          const [start, end] = timeRangeMicroseconds(extent.timeRange);
          return `${prefix}#T#${pad(start, US_WIDTH)}#${pad(end, US_WIDTH)}`;
        }
        case 'time_point':
          return `${prefix}#P#${pad(rationalToMicroseconds(extent.time), US_WIDTH)}`;
        case 'page_range':
          return `${prefix}#G#${pad(extent.pageStart, PAGE_WIDTH)}#${pad(extent.pageEnd, PAGE_WIDTH)}`;
        case 'region': {
          const b = extent.box;
          const frame = extent.frameTime
            ? pad(rationalToMicroseconds(extent.frameTime), US_WIDTH)
            : '-';
          return (
            `${prefix}#R#${regionCoordinate(b.x)}#${regionCoordinate(b.y)}` +
            `#${regionCoordinate(b.width)}#${regionCoordinate(b.height)}#${frame}`
          );
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// What travels beside a reference
// ---------------------------------------------------------------------------

export const ProvenanceSchema = z
  .object({ namespace: nonEmpty, version: z.number().int().min(1), rowId: nonEmpty })
  .strict();
export type Provenance = z.infer<typeof ProvenanceSchema>;

export const MetadataSelectionSchema = z
  .object({
    include: z.union([z.literal('all'), z.array(nonEmpty)]).optional(),
    versions: z.record(z.string(), z.number().int().min(1)).optional(),
  })
  .strict()
  .refine((m) => !Array.isArray(m.include) || new Set(m.include).size === m.include.length, {
    message: 'include must not repeat a namespace',
  });
export type MetadataSelection = z.infer<typeof MetadataSelectionSchema>;

export const SubjectInputSchema = z
  .object({
    ref: RefSchema,
    provenance: z.array(ProvenanceSchema).optional(),
    metadata: MetadataSelectionSchema.optional(),
  })
  .strict();
export type SubjectInput = z.infer<typeof SubjectInputSchema>;

/** Parse a subject (ref + provenance + metadata selection); throws `RefError`. */
export function parseSubjectInput(raw: unknown): SubjectInput {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    throw new RefError('a subject must be an object');
  }
  if ('ref' in raw) parseRef((raw as { ref: unknown }).ref); // pointed smuggled-key message
  const result = SubjectInputSchema.safeParse(raw);
  if (!result.success) throw new RefError(result.error.message);
  return result.data;
}

// ---------------------------------------------------------------------------
// URL form: `?seg=<extent>` on the asset route
// ---------------------------------------------------------------------------
//
//   t:12.5-18.25        time range, seconds (start-end)
//   p:12.5              time point, seconds
//   g:3-4               page range (1-based, inclusive)
//   r:0.1,0.2,0.3,0.25  region (x,y,w,h as fractions)            — a still
//   r:0.1,0.2,0.3,0.25@8  region at a frame time, seconds         — a moving image
//
// Seconds are written with up to 6 decimals and read back as `{value, rate: 1}`,
// so a URL round-trips to the same canonical key it was written from, and a
// hand-edited `seg=t:10-20` means what it says.

const SECONDS_RE = /^\d+(?:\.\d{1,6})?$/;

function secondsText(t: RationalTime): string {
  // Exact to the microsecond, then trimmed — never a float round trip.
  const us = rationalToMicroseconds(t);
  const whole = us / 1_000_000n;
  const frac = (us % 1_000_000n).toString().padStart(6, '0').replace(/0+$/, '');
  return frac ? `${whole}.${frac}` : `${whole}`;
}

function readSeconds(text: string): RationalTime | null {
  if (!SECONDS_RE.test(text)) return null;
  const [whole, frac = ''] = text.split('.');
  // `12.5` -> {value: 125, rate: 10}: exact, and canonicalises identically to 12.5 s.
  const scale = 10 ** frac.length;
  return { value: Number(whole) * scale + Number(frac || 0), rate: scale };
}

/** Serialise an extent for the `?seg=` route param. */
export function serializeExtentParam(extent: Extent): string {
  switch (extent.kind) {
    case 'time_range': {
      const [startUs, endUs] = timeRangeMicroseconds(extent.timeRange);
      const toText = (us: bigint) => secondsText({ value: Number(us), rate: 1_000_000 });
      return `t:${toText(startUs)}-${toText(endUs)}`;
    }
    case 'time_point':
      return `p:${secondsText(extent.time)}`;
    case 'page_range':
      return `g:${extent.pageStart}-${extent.pageEnd}`;
    case 'region': {
      // Coordinates in their CANONICAL fixed-point form (millionths, the same rounding
      // the key uses), so a URL can never carry a float's exponent spelling and a
      // round trip lands on the same key.
      const coord = (n: number) => {
        const millionths = roundHalfEven(multiplyInt(exactRational(n), REGION_SCALE));
        const whole = millionths / 1_000_000n;
        const frac = (millionths % 1_000_000n).toString().padStart(6, '0').replace(/0+$/, '');
        return frac ? `${whole}.${frac}` : `${whole}`;
      };
      const b = extent.box;
      const [w, h] = [coord(b.width), coord(b.height)];
      if (w === '0' || h === '0') {
        // Thinner than a millionth of the content rect: the canonical key already
        // records it as size 0, and a URL cannot name a region nothing can see.
        throw new RefError('a region thinner than one millionth of the frame has no URL form');
      }
      const frame = extent.frameTime ? `@${secondsText(extent.frameTime)}` : '';
      return `r:${coord(b.x)},${coord(b.y)},${w},${h}${frame}`;
    }
  }
}

/**
 * Where a player should open on an extent: its in point, and for a time range the out
 * point to highlight. `null` for an extent with no time (pages, a region on a still).
 */
export function extentSeekSeconds(
  extent: Extent
): { startSeconds: number; endSeconds?: number } | null {
  const seconds = (us: bigint) => Number(us) / 1_000_000;
  switch (extent.kind) {
    case 'time_range': {
      const [start, end] = timeRangeMicroseconds(extent.timeRange);
      return { startSeconds: seconds(start), endSeconds: seconds(end) };
    }
    case 'time_point':
      return { startSeconds: seconds(rationalToMicroseconds(extent.time)) };
    case 'region':
      return extent.frameTime
        ? { startSeconds: seconds(rationalToMicroseconds(extent.frameTime)) }
        : null;
    default:
      return null;
  }
}

/** Parse a `?seg=` route param; `null` for anything malformed (the route treats it as absent). */
export function parseExtentParam(text: string): Extent | null {
  const match = /^([tpgr]):(.*)$/.exec(text);
  if (!match) return null;
  const [, kind, rest] = match;
  try {
    switch (kind) {
      case 't': {
        const parts = rest.split('-');
        if (parts.length !== 2) return null;
        const start = readSeconds(parts[0]);
        const end = readSeconds(parts[1]);
        if (!start || !end) return null;
        const startSec = rationalSeconds(start);
        const endSec = rationalSeconds(end);
        const dur = {
          num: endSec.num * startSec.den - startSec.num * endSec.den,
          den: endSec.den * startSec.den,
        };
        if (dur.num <= 0n) return null;
        const extent = ExtentSchema.safeParse({
          kind: 'time_range',
          timeRange: {
            start_time: start,
            duration: { value: Number(dur.num), rate: Number(dur.den) },
          },
        });
        return extent.success ? extent.data : null;
      }
      case 'p': {
        const time = readSeconds(rest);
        if (!time) return null;
        const extent = ExtentSchema.safeParse({ kind: 'time_point', time });
        return extent.success ? extent.data : null;
      }
      case 'g': {
        const m = /^(\d+)-(\d+)$/.exec(rest);
        if (!m) return null;
        const extent = ExtentSchema.safeParse({
          kind: 'page_range',
          pageStart: Number(m[1]),
          pageEnd: Number(m[2]),
        });
        return extent.success ? extent.data : null;
      }
      case 'r': {
        const [boxText, frameText] = rest.split('@');
        const nums = boxText.split(',');
        if (nums.length !== 4 || nums.some((n) => !/^\d+(?:\.\d+)?$/.test(n))) return null;
        const [x, y, width, height] = nums.map(Number);
        const frameTime = frameText === undefined ? undefined : readSeconds(frameText);
        if (frameText !== undefined && !frameTime) return null;
        const extent = ExtentSchema.safeParse({
          kind: 'region',
          box: { x, y, width, height },
          ...(frameTime ? { frameTime } : {}),
        });
        return extent.success ? extent.data : null;
      }
      default:
        return null;
    }
  } catch {
    return null;
  }
}
