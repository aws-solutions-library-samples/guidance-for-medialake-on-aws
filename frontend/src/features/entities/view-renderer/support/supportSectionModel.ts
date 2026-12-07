/**
 * The four support sections' pure model — `timeline`, `map`, `graph-launcher` and
 * `help-block`, everything decidable without a DOM, router or provider. `.ts`, not `.tsx`,
 * so it spends none of the `react-refresh/only-export-components` budget; the dashed class
 * registers live here because a literal Tailwind class is data and this repo has no safelist.
 *
 * Timeline markers are always informational, never deep links. Four independent reasons, all
 * still true: no seeded ENTITY type declares `timecode` or `timerange` (the seeded ones are
 * asset-scope); a `timecode` value is an OTIO object, and `headerBindings`'
 * `coerceBindingValue` returns `null` for every object rather than rendering
 * `[object Object]`; nothing on the wire pairs a time value with an asset id on an entity
 * page; and `assetDetailSearchSchema` accepts no timecode param, with seek reached through a
 * ref populated on player mount rather than a URL read.
 *
 * `date` and `datetime` ARE reachable, so what ships is a scale spanning min→max of the
 * resolved values with one marker per value and malformed values omitted per row.
 *
 * The map has ONE geo source and the ordinary resolver does not serve it:
 *
 * - A `geoPoint` compiles to an object with members `lat` and `lon` — not `latitude`,
 *   `longitude` or `lng` (`schema/domain/compiler.py`) — and objects are nulled by
 *   `coerceBindingValue`, which is why {@link resolveObjectBinding} exists.
 * - Declaration-time `constraints.lat/lon` are write-only: validated, stored, read by
 *   nothing. Never a map centre.
 * - `address` and `timezone` still come from the `STACKED_HEADER_METADATA_KEYS`
 *   string convention, shared with the header so the two cannot disagree. The
 *   `latitude`/`longitude` pair that used to sit beside them — and the `source:
 *   'legacy'` arm of `geoPointOf` that read it — was removed with
 *   the location-edit work: it was field-name guessing, and it let a
 *   bound `{lat, lon}` field plot regardless of its declared type, so a map bound
 *   to a non-geo field never reached its "bound fields are not geo fields" state.
 *
 * The seeded `location` type declares `coordinates` as a `geoPoint`, so the geo-typed
 * arm is the live path on a seeded deployment.
 */

import { logger } from '@/utils/logger';
import type { Entity } from '../../types';
import {
  STACKED_HEADER_METADATA_KEYS,
  resolveBinding,
  resolveFirstMetadataKey,
} from '../headerBindings';
import { classifyEdgeValue } from '../relationships/relationshipSectionModel';
import type { ViewDefinitionBody, ViewGraphConfig, ViewSectionDefinition } from '../types';

// One-shot logging

/**
 * Degradations already reported, so a re-render does not re-report them.
 *
 * Every condition reported through here is a property of the DEFINITION or of the
 * entity payload, neither of which changes between renders — and a section re-renders
 * on every query transition, which would otherwise make one authoring mistake a log
 * flood.
 */
const reported = new Set<string>();

function reportOnce(key: string, message: string, context: Record<string, unknown>): void {
  if (reported.has(key)) return;
  reported.add(key);
  logger.warn(message, context);
}

/**
 * Clear the one-shot log dedupe.
 *
 * A TEST SEAM, the same shape as `resetRelationshipSectionWarnings` /
 * `resetAssetSectionWarnings` / `resetSectionSkeletonWarnings`: "exactly one warning"
 * is a claim about a run, and a module-level set that outlived a test would make the
 * second test asserting it see zero. Production never calls this.
 */
export function resetSupportSectionWarnings(): void {
  reported.clear();
}

// Bound field names — the one channel a timeline or a map has

/**
 * The section's authored field names, in AUTHORED order, or `[]`.
 *
 * `bindings.fields` is the SAME key `sectionSkeletons.boundFieldCount` and
 * `metadataSectionModel.fieldsBinding` already read, and it is the only channel either
 * of these components has: `section` is `additionalProperties: false` in the contract
 * and there is no timeline profile and no map profile of any name, while `bindings` is
 * an open object ("Permissive at the structural stage"). Recorded so the
 * builder writes the same key rather than inventing a third convention.
 *
 * Authored order is load-bearing for both readers: it breaks timeline ties
 * deterministically, and it is the precedence order the map's geo arm walks.
 */
export function boundFieldNames(section: ViewSectionDefinition): string[] {
  const fields = section.bindings?.fields;
  if (!Array.isArray(fields)) return [];
  const seen = new Set<string>();
  const named: string[] = [];
  for (const field of fields) {
    if (typeof field !== 'string') continue;
    const key = field.trim();
    if (key === '' || seen.has(key)) continue;
    seen.add(key);
    named.push(key);
  }
  return named;
}

// The timeline's date scale

/** Which precision the payload actually stated. */
export type TimeValueKind = 'date' | 'datetime';

/** One classified time value. */
export interface TimeValue {
  kind: TimeValueKind;
  /** The value verbatim, so the renderer formats at the stated precision. */
  iso: string;
  /** Epoch ms — the scale position only, never displayed. */
  timestamp: number;
}

/** Does the ISO string carry a time part? Decides `date` vs `datetime`. */
const HAS_TIME_PART = /[T ]\d{2}:\d{2}/;

/** `YYYY-MM-DD`, captured, for {@link localCalendarDate}. */
const CALENDAR_DATE = /^(\d{4})-(\d{2})-(\d{2})/;

/**
 * Classify one resolved binding value as a timeline point, or `null`.
 *
 * **Reuses `classifyEdgeValue`'s date arm rather than writing a second date
 * heuristic**, as intended: that module already handles full ISO dates and
 * datetimes, and the field name is passed as `''` deliberately so its
 * range-NAMED-field arm (`readsAsRange`) cannot fire — a range is not a point on this
 * scale.
 *
 * What is REFUSED, and why each refusal is right rather than lazy:
 *
 * - **a bare year** (`'2024'`) — `classifyEdgeValue` calls it a `tag`, and that is the
 *   honest answer here too: a year is a span, and placing it at January 1 would
 *   fabricate a day the payload never stated. It is also the value `formatDate`
 *   mis-renders (a known timezone bug), so accepting it would reintroduce that.
 * - **a date RANGE** (`'2024-01-01/2024-06-01'`, or a `creditRange` pair) — two
 *   instants, so it wants a span marker, which is a different anatomy this story does
 *   not draw. Recorded as a residual rather than silently collapsed to one end.
 * - **anything non-date** — the AC says "non-date bindings fail validation upstream",
 *   which is a claim about the semantic validator. That validator does not
 *   exist, so a non-date binding reaches this component and is omitted here with the
 *   upstream gate recorded as owed.
 * - **an unparseable ISO-shaped string** (`'2024-13-45'`) — shaped like a date,
 *   `Date.parse` says otherwise. `NaN` on a scale is not a position.
 */
export function classifyTimeValue(value: string | null | undefined): TimeValue | null {
  if (typeof value !== 'string') return null;
  // `''` as the field name: `classifyEdgeValue` consults the NAME only for its
  // range-named-field arm, and a range is not a point here.
  const cell = classifyEdgeValue('', value);
  if (cell.kind !== 'date') return null;
  const iso = cell.parts[0];
  const timestamp = Date.parse(iso);
  if (!Number.isFinite(timestamp)) return null;
  return { kind: HAS_TIME_PART.test(iso) ? 'datetime' : 'date', iso, timestamp };
}

/**
 * A `YYYY-MM-DD` value as a `Date` at LOCAL midnight, or `null`.
 *
 * **Not cosmetic, and not something the design anticipated.** `formatDate` is
 * `new Intl.DateTimeFormat(locale).format(new Date(value))`, and `new
 * Date('2024-05-01')` is parsed as midnight **UTC** then formatted **locally** — so a
 * date-only marker rendered "Apr 30, 2024" in every negative-offset timezone, a day
 * the payload never stated. That is the bare-year bug (`formatDate('2024')`)
 * one precision up: the relationship chrome guarded the year-only case with `isYearOnlyPart` and left the
 * date-only case, which nothing in 1.13 rendered.
 *
 * A `datetime` needs none of this: it names an instant (`Z` or an offset), so its
 * local calendar date is a fact about the reader's timezone rather than a shift.
 *
 * Returns a `Date` rather than a formatted string so the renderer keeps the locale.
 *
 * **Recorded limit:** `vitest.config.ts` pins no `TZ`, so a runner in UTC cannot tell
 * this apart from `new Date(iso)`. The rows that cover it assert the LOCAL
 * components, which states the intent unconditionally, and discriminate on any
 * non-UTC runner (this repo's is `America/Los_Angeles`).
 */
export function localCalendarDate(iso: string): Date | null {
  const parts = CALENDAR_DATE.exec(iso);
  if (!parts) return null;
  const date = new Date(Number(parts[1]), Number(parts[2]) - 1, Number(parts[3]));
  return Number.isFinite(date.getTime()) ? date : null;
}

/** Why a bound field produced no marker. */
export type TimelineDropReason = 'unresolvable' | 'not-a-date';

/** One bound field that produced no marker, kept so the caller can say what was lost. */
export interface DroppedTimelineBinding {
  field: string;
  reason: TimelineDropReason;
  /** The resolved value, when there was one. `null` for `unresolvable`. */
  value: string | null;
}

/** One rendered marker. INFORMATIONAL — it has no target. See the module doc. */
export interface TimelineMarker {
  /** The bound field name, exactly as authored. Stable identity for the marker. */
  field: string;
  /** Humanized field name — the marker's label. */
  label: string;
  kind: TimeValueKind;
  iso: string;
  timestamp: number;
  /** Percent along the track, {@link TIMELINE_SCALE_INSET_PCT}…100-inset. */
  position: number;
}

/** The whole scale: what renders, what was dropped, and how many were authored. */
export interface TimelineScale {
  markers: TimelineMarker[];
  dropped: DroppedTimelineBinding[];
  /** Authored bound-field count. `0` is the UNBOUND state, not an empty one. */
  boundCount: number;
}

/**
 * How far in from each end the scale's extremes sit, in percent.
 *
 * A marker's GLYPH is centred on its position with a transform, so a glyph at 0% would
 * hang half outside the rail. The inset is in the MODEL rather than the component so
 * the number is table-testable and so the two ends are symmetric by construction.
 *
 * The inset governs the glyph rail only — the marker TEXT is a flowed row of equal
 * cells and never reads a position. See {@link TIMELINE_ANATOMY}.
 */
export const TIMELINE_SCALE_INSET_PCT = 8;

/** A single marker centres — there is no span to place it on. */
export const TIMELINE_SINGLE_MARKER_PCT = 50;

/** the design system's track height, in px — `DESIGN.md:234` "5px track". */
const TIMELINE_TRACK_PX = 5;

/** the design system's ring-marker diameter, in px — `DESIGN.md:234` "13px ring markers". */
const TIMELINE_GLYPH_PX = 13;

/**
 * The timeline strip's anatomy, in px, because it is ARITHMETIC rather than styling.
 *
 * `DESIGN.md:234` specifies *"5px track, tinted-primary coverage fill, 13px ring
 * markers; marker row of mono timecodes + 9.5px labels"*, and
 * `mockups/key-entity-page-episode.html` implements exactly that: `.tlbar` is the 5px
 * rail carrying absolutely-positioned 13px `.tlmk` glyphs at the true timestamps, and
 * `.tlrow` is a SEPARATE `display:flex; justify-content:space-between` row of
 * `flex:1; min-width:0` cells. **That split is the collision handling** — glyphs can
 * crowd harmlessly because they carry no text, and every text cell gets `1/n` of the
 * width and ellipsises.
 *
 * These live in the model, as inline-style VALUES rather than as Tailwind classes, for
 * two reasons. Tailwind has no safelist in this repo, so an interpolated
 * `top-[${x}px]` produces no styling at all. And jsdom stores
 * inline properties while resolving no classes, so a value here is assertable while
 * `size-[13px]` is only a string — which is how a load-bearing
 * height once survived being tripled unnoticed.
 *
 * `glyphTopPx` is DERIVED, never pasted: it is the offset that centres the glyph on the
 * track, which is what the mockup's `top:-4.5px` against a 5px bar means. Change either
 * dimension and the alignment follows.
 */
export const TIMELINE_ANATOMY = {
  trackPx: TIMELINE_TRACK_PX,
  glyphPx: TIMELINE_GLYPH_PX,
  /** `(track - glyph) / 2` — the glyph's centre on the track's centre. */
  glyphTopPx: (TIMELINE_TRACK_PX - TIMELINE_GLYPH_PX) / 2,
} as const;

/**
 * The markers a timeline section renders, from its authored date bindings resolved
 * against the page entity.
 *
 * Zero requests: a timeline reads the entity, which is already a page-open read.
 *
 * - **resolution goes through the EXISTING four-arm resolver** (`resolveBinding`,
 *   extended to match `read_plane.resolve_binding`: top-level → flat →
 *   dotted `namespace.field` → a `sort()`-ordered scan of namespace payloads). No
 *   fifth resolution order is invented here.
 * - **a malformed or unresolvable value omits ITS marker and keeps the others** — the
 *   AC's "malformed values omit per row" — and the drop is logged **once per section**
 *   naming every dropped field, not once per value.
 * - **order is by timestamp ascending, ties broken by AUTHORED order**, so the same
 *   definition always renders the same sequence.
 * - **position spans min→max.** All-equal timestamps have no span, so every marker
 *   centres rather than dividing by zero.
 *
 * @param humanize - the caller's field-name humanizer
 *   (`humanizeFieldName` from `components/entity-metadata-model.ts`), injected the same
 *   way `edgeColumns` takes its own so this module stays free of the component layer.
 */
export function timelineMarkers(
  section: ViewSectionDefinition,
  entity: Entity | undefined,
  humanize: (field: string) => string
): TimelineScale {
  const fields = boundFieldNames(section);
  const dropped: DroppedTimelineBinding[] = [];
  const resolved: Array<{ field: string; order: number; time: TimeValue }> = [];

  fields.forEach((field, order) => {
    const value = resolveBinding(entity, field);
    if (value === null) {
      dropped.push({ field, reason: 'unresolvable', value: null });
      return;
    }
    const time = classifyTimeValue(value);
    if (time === null) {
      dropped.push({ field, reason: 'not-a-date', value });
      return;
    }
    resolved.push({ field, order, time });
  });

  if (dropped.length > 0) {
    reportOnce(
      // The REASON is part of the key, not only of the payload. The same field set
      // legitimately drops for two different reasons over a session — an entity whose
      // fields are unset (`unresolvable`) and one whose fields hold garbage
      // (`not-a-date`) are two different diagnoses of the same authored section, and the
      // dedupe set is module-level, so a field-only key made whichever fired first
      // suppress the other permanently. Reporting the wrong reason for the one authoring
      // mistake this log exists to diagnose is worse than reporting twice.
      `timeline:${section.id}:${dropped.map((entry) => `${entry.field}:${entry.reason}`).join(',')}`,
      '[EntityView] timeline bindings omitted — they resolved to nothing a date scale can place',
      {
        sectionId: section.id,
        dropped: dropped.map(({ field, reason }) => ({ field, reason })),
        // The upstream gate the AC assumes ("non-date bindings fail validation
        // upstream") is the semantic validator, which does not exist — so a
        // non-date binding reaches this component and this is the only signal.
        upstreamValidator: 'story-3.2 semantic validation (not shipped)',
      }
    );
  }

  resolved.sort((a, b) => a.time.timestamp - b.time.timestamp || a.order - b.order);

  const min = resolved.length > 0 ? resolved[0].time.timestamp : 0;
  const max = resolved.length > 0 ? resolved[resolved.length - 1].time.timestamp : 0;
  const span = max - min;
  const track = 100 - TIMELINE_SCALE_INSET_PCT * 2;

  return {
    boundCount: fields.length,
    dropped,
    markers: resolved.map(({ field, time }) => ({
      field,
      label: humanize(field),
      kind: time.kind,
      iso: time.iso,
      timestamp: time.timestamp,
      position:
        span === 0
          ? TIMELINE_SINGLE_MARKER_PCT
          : TIMELINE_SCALE_INSET_PCT + ((time.timestamp - min) / span) * track,
    })),
  };
}

// The map's geo resolution

/**
 * The object-aware sibling of `resolveBinding`, with the SAME four arms in the same
 * order.
 *
 * **`resolveBinding` cannot be reused, structurally.** Its last step is
 * `coerceBindingValue`, which returns `null` for every object *on purpose* — *"a
 * header slot cannot render them, and `String(value)` would render `[object
 * Object]`"* — and a `geoPoint` **is** an object (`compiler.py:206-221`). So the one
 * resolver in the feature is the one resolver that can never surface a coordinate.
 *
 * The arms are duplicated rather than shared because the two functions differ in their
 * RETURN TYPE at the leaf, which is the whole point: one coerces to a display string
 * and the other hands back the object. Recorded as a residual — the four-arm WALK
 * could be shared with a leaf callback, which is a `headerBindings` change with no
 * failing test today.
 */
export function resolveObjectBinding(
  entity: Entity | undefined,
  path: string | undefined | null
): Record<string, unknown> | null {
  if (!entity || !path) return null;

  const direct = (entity as unknown as Record<string, unknown>)[path];
  const directObject = plainObject(direct);
  if (directObject !== null) return directObject;

  const metadata = entity.metadata;
  if (!metadata) return null;

  const flat = plainObject(metadata[path]);
  if (flat !== null) return flat;

  const dot = path.indexOf('.');
  if (dot > 0) {
    const namespace = plainObject(metadata[path.slice(0, dot)]);
    const nested = namespace === null ? null : plainObject(namespace[path.slice(dot + 1)]);
    if (nested !== null) return nested;
  }

  // `sort()`ed, exactly like the backend's `for namespace in sorted(metadata)`, so two
  // namespaces carrying the same field name resolve the same way in both planes.
  for (const namespace of Object.keys(metadata).sort()) {
    const payload = plainObject(metadata[namespace]);
    const scanned = payload === null ? null : plainObject(payload[path]);
    if (scanned !== null) return scanned;
  }
  return null;
}

/** A non-null, non-array object, or `null`. Arrays are not field maps. */
function plainObject(value: unknown): Record<string, unknown> | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

/**
 * The geo-classified field TYPES, as a SET.
 *
 * Matched against a set rather than `=== 'geoPoint'` because the field-type spec says so in as
 * many words: the normative vocabulary may grow (`GEO_FIELD_TYPES` is a
 * `frozenset` on the backend for the same reason,
 * `schema/domain/field_types.py:82`), and a second geo type would then be a
 * one-line addition here instead of a silently unsupported field.
 */
export const GEO_FIELD_TYPES: ReadonlySet<string> = new Set(['geoPoint']);

/**
 * Which source produced a coordinate. Rendered as a `data-*` attribute.
 *
 * One member. `'legacy'` (the `latitude`/`longitude` string convention) was
 * removed with the location-edit work; the type stays a union
 * so a second geo source is a one-line addition, and so `data-geo-source` keeps
 * meaning "which arm" rather than becoming a boolean.
 */
export type GeoSource = 'geoPoint';

/** A resolved coordinate. */
export interface GeoPoint {
  lat: number;
  lon: number;
  source: GeoSource;
  /** The bound geoPoint field it came from. */
  field: string;
}

const LAT_BOUND = 90;
const LON_BOUND = 180;

/** A finite number inside `[-bound, bound]`, or `null`. Booleans are refused. */
function coordinate(value: unknown, bound: number): number | null {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed === '') return null;
    return coordinate(Number(trimmed), bound);
  }
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return value >= -bound && value <= bound ? value : null;
}

/**
 * A `{lat, lon}` pair out of a resolved geo object, or `null`.
 *
 * **`lat`/`lon` only.** Those are the compiled contract's property names
 * (`compiler.py`), both `required` there even though the declaration-time
 * constraints make them optional — *"a stored geo value with only a latitude is not a
 * point"*. `latitude`/`longitude`/`lng` are NOT read: they were the removed legacy
 * convention's spellings, and a geoPoint stored under them is a data defect the
 * caller reports (`geoPointOf`), not a shape to quietly accept.
 */
function latLonOf(payload: Record<string, unknown>): { lat: number; lon: number } | null {
  const lat = coordinate(payload.lat, LAT_BOUND);
  const lon = coordinate(payload.lon, LON_BOUND);
  return lat === null || lon === null ? null : { lat, lon };
}

/**
 * The coordinate a map card plots, or `null`.
 *
 * ONE source: **a capabilities-typed `geoPoint` field**, walked in AUTHORED order,
 * resolved with {@link resolveObjectBinding} because `resolveBinding` nulls objects.
 * A geo-typed field whose stored value is not a valid point is reported once — that
 * is a data problem, not an authoring one, and it is otherwise indistinguishable
 * from an unset field.
 *
 * There is deliberately no fallback. The `latitude`/`longitude` string-convention
 * arm that used to follow was field-name guessing and was removed
 * with the location-edit work: a section that binds no geo field plots
 * nothing and says so (`MAP_UNBOUND`), and a type with no geo field has no
 * coordinate to show.
 *
 * @param isGeoField - whether a bare field name is geo-classified for this entity
 *   type, injected so the model needs no capabilities query. The caller reads
 *   `keys.{field}.type` off `@/shared/api/capabilities` and matches it against
 *   {@link GEO_FIELD_TYPES}.
 */
export function geoPointOf(
  section: ViewSectionDefinition,
  entity: Entity | undefined,
  isGeoField: (field: string) => boolean
): GeoPoint | null {
  for (const field of boundFieldNames(section)) {
    if (!isGeoField(field)) continue;
    const payload = resolveObjectBinding(entity, field);
    if (payload === null) continue;
    const point = latLonOf(payload);
    if (point === null) {
      reportOnce(
        `geoPoint:${section.id}:${field}`,
        '[EntityView] a geo-classified field resolved to a value that is not a WGS-84 point',
        { sectionId: section.id, field, keys: Object.keys(payload).sort() }
      );
      continue;
    }
    return { ...point, source: 'geoPoint', field };
  }
  return null;
}

/** Decimal places a rendered/copied coordinate keeps — ~11cm at the equator. */
export const COORDINATE_PRECISION = 6;

/**
 * `"{lat}, {lon}"` — the ONE formatter, so the line on screen and the string Copy GPS
 * writes are identical by construction rather than by two matching call sites.
 *
 * Trailing zeros are dropped (`Number(...)` after `toFixed`), so a legacy `"51.50"`
 * renders as `51.5`. That is a normalisation of the author's string, recorded rather
 * than avoided: the alternative is two spellings of one coordinate, one of them
 * copyable and the other not.
 */
/**
 * Turn a provider place grain into something a person reads: `PointOfInterest` →
 * `Point of interest`, `PointAddress` → `Point address`.
 *
 * Raw provider enums are exactly the "machine output surfaced as UI" case the app
 * avoids elsewhere, and this one is read by someone deciding whether an automatically
 * resolved location is plausible — so it has to be plain language, not a payload value.
 * Unknown values pass through split on their word boundaries rather than being dropped:
 * a grain we have not seen is still better evidence than nothing.
 */
export function humanizePlaceType(value: string): string {
  const spaced = value
    .replace(/[_-]+/g, ' ')
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .trim();
  if (spaced.length === 0) return value;
  const lower = spaced.toLowerCase();
  return lower.charAt(0).toUpperCase() + lower.slice(1);
}

export function formatCoordinates(point: Pick<GeoPoint, 'lat' | 'lon'>): string {
  const round = (value: number) => String(Number(value.toFixed(COORDINATE_PRECISION)));
  return `${round(point.lat)}, ${round(point.lon)}`;
}

/** The geo field lines the card owns (DESIGN → Location map card). */
export interface GeoLines {
  address: string | null;
  /** From {@link formatCoordinates}, so it agrees with the pin. */
  coordinates: string | null;
  timezone: string | null;
  /** Which source produced {@link coordinates}. `null` when there is none. */
  source: GeoSource | null;
}

/**
 * The address / coordinates / timezone lines.
 *
 * `address` and `timezone` are the shipped `STACKED_HEADER_METADATA_KEYS` strings —
 * there is no geo TYPE for either, and inventing a third convention for them is
 * exactly what reusing that constant avoids. `coordinates` comes from
 * {@link geoPointOf}, so the line and the pin are the same fact.
 *
 * **On a seeded deployment all three are absent**: `_ENTITY_CORE` plus the seeded
 * `location` type declare `locationType`/`country`/`region` and no address,
 * coordinate or timezone field of any kind. Those fields do not exist yet.
 */
export function geoLines(
  section: ViewSectionDefinition,
  entity: Entity | undefined,
  isGeoField: (field: string) => boolean
): GeoLines {
  const point = geoPointOf(section, entity, isGeoField);
  return {
    address: resolveFirstMetadataKey(entity, STACKED_HEADER_METADATA_KEYS.address),
    coordinates: point === null ? null : formatCoordinates(point),
    timezone: resolveFirstMetadataKey(entity, STACKED_HEADER_METADATA_KEYS.timezone),
    source: point?.source ?? null,
  };
}

// Zoom

/**
 * The zoom range the card's own controls move through.
 *
 * A card-local number with no provider to feed, and that is the whole point: it is
 * what a provider WOULD consume, it changes something observable
 * (`data-map-zoom` plus the readout between the two buttons), and each button
 * disables at its bound — so neither control is ever a press that does nothing.
 *
 * The ceiling is the web-mercator tile-zoom maximum every candidate provider shares
 * (`22`, building scale), and the default is street scale.
 *
 * **The floor is `1`, not the providers' `0`, and that is deliberate.** The shared
 * provider range starts at `0` — the whole world in a single tile — and this card is a
 * LOCATION card: a view that has zoomed out until the marker means "somewhere on
 * Earth" says nothing about the place the section exists to show, so the floor stops
 * one step above it. The doc previously named `0` as this constant's own floor, which
 * was a range the value never had; the values are the source of truth and the bound
 * rows assert them against literals so a future edit cannot make the two disagree
 * silently again.
 */
export const MAP_ZOOM = { min: 1, max: 22, default: 14 } as const;

/** Clamp a zoom level into {@link MAP_ZOOM}. */
export function clampZoom(level: number): number {
  if (!Number.isFinite(level)) return MAP_ZOOM.default;
  return Math.min(Math.max(Math.round(level), MAP_ZOOM.min), MAP_ZOOM.max);
}

// The graph launcher's gate

/**
 * Whether the definition places a graph LAUNCHER SECTION.
 *
 * **`=== true` on both flags, defaulted IN CODE.** The contract's
 * `graph.enabled: {default: false}` and `launchPoints.launcherSection: {default:
 * false}` are JSON-Schema ANNOTATIONS and no validator in this stack applies
 * defaults, so an omitting body arrives `undefined` — the same trap
 * `headerBindings.isBreadcrumbEnabled` and `metadataSectionModel.isInlineEditingEnabled`
 * both record. Reading either as `!== false` would launch the graph from every
 * definition that never mentioned it.
 *
 * The header's counterpart is `headerAffordances.shouldRenderGraphLauncher`, which
 * reads `launchPoints.headerAction`. Two launch points, two gates, one config block;
 * they are deliberately separate because a definition may place either without the
 * other.
 *
 * **No capability gate**, deliberately: the graph block carries PRESENTATION
 * constraints only, never access control.
 */
export function isGraphLauncherEnabled(graph: ViewGraphConfig | null | undefined): boolean {
  return graph?.enabled === true && graph?.launchPoints?.launcherSection === true;
}

/** {@link isGraphLauncherEnabled} against a whole definition body. */
export function isGraphLauncherEnabledFor(body: ViewDefinitionBody | null | undefined): boolean {
  return isGraphLauncherEnabled(body?.graph);
}

// The help block

/** Authored help text, both parts trimmed. */
export interface HelpTextContent {
  title: string | null;
  /** Non-empty. Rendered as a PLAIN TEXT NODE — see `HelpBlockSection`. */
  body: string;
}

/**
 * The section's authored help text, or `null` — and `null` IS the authoring gap.
 *
 * The contract's `helpText` is `{title?: string, body: string}`, closed, with `body`
 * required — but the section's `if/then` only **forbids** `helpText` on a
 * non-help-block section; it does not **require** it on a help-block. So a
 * `help-block` carrying no `helpText` at all is structurally valid, and that is the
 * gap the unbound state exists for.
 *
 * A blank `body` is the same gap one step quieter: `body: "   "` satisfies the schema
 * and renders an empty box, so it is refused here instead.
 */
export function helpTextOf(section: ViewSectionDefinition): HelpTextContent | null {
  const help = section.helpText;
  if (!help) return null;
  const body = typeof help.body === 'string' ? help.body.trim() : '';
  if (body === '') return null;
  const title = typeof help.title === 'string' ? help.title.trim() : '';
  return { title: title === '' ? null : title, body };
}

// The two dashed class registers live in `../emptyBlocks.ts`
//
// `DESIGNED_EMPTY_CLASS` and `AUTHORING_GAP_CLASS` were declared HERE, byte-identical
// to copies in `assets/AssetChrome.tsx` and `relationships/RelationshipChrome.tsx`,
// with a test comparing two of the three. They now have one home — `../emptyBlocks.ts`,
// a `.ts` module all three chrome modules import — so the copies cannot exist. See that
// file for why the original "a `.tsx` module cannot export a const" reason was wrong.
