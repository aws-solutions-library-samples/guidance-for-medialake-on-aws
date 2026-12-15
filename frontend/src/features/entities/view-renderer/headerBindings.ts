/**
 * Header binding RESOLUTION — the runtime half of the header.
 *
 * The semantic validator owns binding *validation* (does this path name a real field?). This
 * module owns *resolution*, whose whole job is to miss gracefully: a
 * malformed or out-of-range value is omitted per row into the partial state, so a
 * missing binding here is **absent** — never the string `"undefined"`, never an
 * empty element, never a throw.
 *
 * ## The precedence table, in one place
 *
 * | Slot | Precedence |
 * |---|---|
 * | Title | `header.titleBinding` → `presentation.titleField` → `entity.name` → the type label |
 * | Subtitle | `header.subtitleBindings[]` (ordered) → `[presentation.subtitleField]` → none |
 * | Thumbnail | `header.thumbnailBinding` → `presentation.thumbnailField` → the entity's own `thumbnail` → monogram |
 * | Badges | `header.badgeBindings[]` resolved, PLUS the hardcoded state chips |
 *
 * Three of those rows carry a decision worth naming:
 *
 * - **Three names exist for one concept.** `presentation.titleField` is the role
 *   POINTER, `displayField` is what the Capabilities Contract renames that same
 *   field to, and `entity.name` is the VALUE. The table above resolves the
 *   pointer against the entity; it never confuses the pointer for the value.
 * - **`entity.thumbnail` is now REAL, and it is the primary-asset arm.** The API
 *   resolves it server-side (`routes/thumbnail_resolution.py`): the type's
 *   `thumbnailField` binding (explicit key art) first, else the PRIMARY ASSET's
 *   projection thumbnail (`primary_asset_id` — auto-assigned on first asset
 *   link, human-overridable via PUT /entities/{id}/primary-asset). So the
 *   client-side arms compose into: authored view binding → Block pointer
 *   (client-resolved key art) → server-resolved (key art → primary asset) →
 *   monogram. The client arms stay ahead so an authored view or a metadata
 *   value the client can see never waits on a server round trip to win.
 * - **Badges are two things, and must stay two things.** The contract's header
 *   carries only field bindings; the design system's status / origin / confidence chips are
 *   top-level `Entity` fields with no binding at all. So the badge row is
 *   `badgeBindings` resolved PLUS those state chips. Said out loud here because a
 *   later story reading the header as fully data-driven would otherwise delete
 *   the chips.
 *
 * ## Untrusted content
 *
 * Everything this module returns is author-entered or metadata-sourced,
 * so untrusted. Callers render it as plain text children — escaped at the
 * component boundary, as entered. No caller may pass any of it to
 * `dangerouslySetInnerHTML`.
 *
 * `.ts`, not `.tsx`: pure functions only.
 */

import { formatDateTime, formatReleaseDate } from '@/shared/utils';
import type { EntityTypePresentation } from '../api';
import { readAnalysisStatus } from '../model/analysisStatus';
import { isMapKeyArt } from '../model/keyArt';
import type { Entity } from '../types';
import type { ViewHeader, ViewSectionStyle } from './types';

/** DESIGN: a FIXED separator, no free text. */
export const SUBTITLE_SEPARATOR = ' · ';

/** The platform default aspect for the header's identity image. */
export const DEFAULT_KEY_ART_ASPECT: NonNullable<ViewSectionStyle['aspect']> = '16:10';

/**
 * Metadata keys the stacked header's description and address line read.
 *
 * **A documented convention, not a binding.** The contract's `header` object is
 * closed and carries no `descriptionBinding` / `addressBindings`, so there is no
 * authorable channel for either — and inventing one in `types.ts` alone would
 * ship a read path no definition can reach. `entity.metadata` IS open
 * (`Record<string, unknown>`), so these keys are reachable by any schema that
 * declares fields of these names. Each part is omitted when absent.
 *
 * ## What that means today: the address clause is UNMET on a seeded deployment
 *
 * Only `description` is reachable. `system_type_seeder`'s `_ENTITY_CORE` declares
 * `name` / `slug` / `aliases` / `description` / `externalIds`, and the seeded
 * `location` type adds `locationType` / `country` / `region` — **no schema the
 * platform seeds declares an address, a coordinate or a timezone field at all**.
 * So on a platform seed the address line never renders, the coordinates never
 * render and the timezone never renders; a *tenant* type naming a field `address`
 * would reach this, which is why the convention is not unreachable in principle.
 * Extending the seeds is separate work (zero-action
 * defaults at mock fidelity).
 *
 * ## Coordinates are NOT a convention key pair (removed)
 *
 * The platform ships **`geoPoint`** as a first-class field type — one WGS-84
 * coordinate carrier with real bounds validation (`schema/domain/field_types.py`,
 * the geo field-type rules). This convention used to
 * carry a `latitude`/`longitude` string-key fallback beside it; that fallback was removed.
 * Two conventional string keys
 * are a weaker model of the same thing — no validation, two ways to be half
 * present — and they are exactly the field-name guessing the geo field rules forbid. The
 * seeded `location` type now declares `coordinates` as a geoPoint and the map
 * section binds it, so the ONLY coordinate source anywhere in the renderer is a
 * capabilities-classified geoPoint field (`geoPointOf`). Address and timezone stay
 * conventional because there is no type to key them on.
 */
export const STACKED_HEADER_METADATA_KEYS = {
  description: 'description',
  address: ['address', 'formattedAddress', 'streetAddress'],
  timezone: ['timezone', 'timeZone', 'tz'],
  /**
   * The provider's own grain for the matched place (`PointOfInterest`, `Street`,
   * `Locality`, `Country`, …).
   *
   * Shown because an automatically resolved location can be confidently wrong in a way
   * only the grain reveals: live, "Tokyo Tower" resolved to a `Street` 8 km away at 0.99
   * and "Colosseum" to a `Locality` in Queensland at 1.0. A reader who can see that a
   * landmark came back as a Street or a town can catch what no score would have flagged.
   */
  placeType: ['placeType', 'place_type'],
  /**
   * The structured parts of a resolved or hand-entered place. The address line is one
   * provider string ("MD, United States"), so without these the region, locality,
   * postal code and ISO country code a lookup stored were never shown anywhere.
   */
  locality: ['locality', 'city'],
  region: ['region', 'state', 'province'],
  postalCode: ['postalCode', 'postal_code', 'zip'],
  countryCode: ['countryCode', 'country_code'],
} as const;

/**
 * Resolve one binding path against an entity.
 *
 * Four arms, tried in order, first hit wins — the SAME precedence the backend
 * read-plane's `resolve_binding` uses (`entities/domain/read_plane.py`), so a
 * Presentation Block resolves to the same value client-side and server-side:
 *
 * 1. a top-level `Entity` field;
 * 2. a flat `entity.metadata[path]` (loose / ungoverned values);
 * 3. a dotted `namespace.field` pointer → `entity.metadata[namespace][field]`;
 * 4. a scan of the namespace payloads in `sort()` order for a bare `field` name —
 *    sorted, like the backend, so two namespaces carrying the same field name
 *    resolve deterministically rather than by object insertion order.
 *
 * Arms 3 and 4 close a known gap ("the frontend `resolveBinding`
 * remains weaker than the backend's dotted/scanning form"), which is what made the
 * key-art write reach for a flat body in the first place. They are APPENDED rather
 * than interleaved, so they can only turn a miss into a hit: no path that resolved
 * before resolves differently now. That is what makes the namespace-qualified
 * key-art write readable — the value lives at `metadata[sourceSchemaId][field]`,
 * which arm 4 finds from the bare field name and arm 3 from a dotted pointer.
 *
 * `metadata` is `Record<string, unknown>`, so a hit is coerced for display and
 * anything non-primitive (object, array, function) is treated as ABSENT rather
 * than rendered as `[object Object]`.
 *
 * Returns `null` for every kind of miss, so a caller has exactly one thing to
 * check. `NaN` counts as a miss too — it is a number that carries no information.
 */
export function resolveBinding(
  entity: Entity | undefined,
  path: string | undefined | null
): string | null {
  return walkBinding(entity, path, coerceBindingValue);
}

/**
 * The same four arms, coerced for a SUMMARY COLUMN instead of a header slot.
 *
 * One difference, and it is the whole reason this exists: **an array of primitives is a
 * value here**. `coerceBindingValue` treats it as absent, correctly — a page title cannot be
 * a list. A summary column can: the seeded `person` type names `aliases` as its third
 * `listColumns` entry, so with the strict coercion every person card showed
 * `name · role · —` forever, on every deployment, and no test noticed because none
 * constructed a column over an array.
 *
 * The walk is SHARED rather than copied (see {@link walkBinding}): a second implementation of
 * the four-arm precedence would be a second answer to "where does this path resolve", and the
 * whole point of that precedence is that it matches the backend's `resolve_binding`.
 */
export function resolveColumnValue(
  entity: Entity | undefined,
  path: string | undefined | null
): string | null {
  return walkBinding(entity, path, coerceColumnValue);
}

/**
 * The four-arm lookup, with the display coercion passed in.
 *
 * Parameterised rather than duplicated. The "advance to the next arm on a miss" semantics are
 * per-COERCER and that is deliberate: with the strict coercion an array at arm 2 is a miss and
 * the search continues (exactly as before this was extracted, so `resolveBinding` is
 * unchanged); with the column coercion it is a hit and the search stops, which is the answer a
 * column wants.
 */
function walkBinding(
  entity: Entity | undefined,
  path: string | undefined | null,
  coerce: (value: unknown) => string | null
): string | null {
  if (!entity || !path) return null;

  const direct = (entity as unknown as Record<string, unknown>)[path];
  if (direct !== undefined) return coerce(direct);

  const metadata = entity.metadata;
  if (!metadata) return null;

  const flat = coerce(metadata[path]);
  if (flat !== null) return flat;

  const dot = path.indexOf('.');
  if (dot > 0) {
    const nested = namespaceField(metadata[path.slice(0, dot)], path.slice(dot + 1), coerce);
    if (nested !== null) return nested;
  }

  for (const namespace of Object.keys(metadata).sort()) {
    const scanned = namespaceField(metadata[namespace], path, coerce);
    if (scanned !== null) return scanned;
  }
  return null;
}

/** One field out of a namespace payload, coerced for display, or `null`. */
function namespaceField(
  payload: unknown,
  field: string,
  coerce: (value: unknown) => string | null
): string | null {
  if (payload === null || typeof payload !== 'object' || Array.isArray(payload)) return null;
  return coerce((payload as Record<string, unknown>)[field]);
}

/**
 * Column coercion: primitives as {@link coerceBindingValue}, plus arrays of primitives joined.
 *
 * `COLUMN_LIST_SEPARATOR` is a comma-space rather than the subtitle's `·`, because a column is
 * read as a list of like things ("Bob, Robert") while a subtitle is read as a sentence of
 * unlike ones ("Director · 1971"). An array whose entries are all non-primitive is still
 * absent — joining `[object Object]`s is worse than a dash.
 */
function coerceColumnValue(value: unknown): string | null {
  if (Array.isArray(value)) {
    const parts = value
      .map((entry) => coerceBindingValue(entry))
      .filter((entry): entry is string => entry !== null);
    return parts.length === 0 ? null : parts.join(COLUMN_LIST_SEPARATOR);
  }
  return coerceBindingValue(value);
}

/** How a multi-valued summary column joins its entries. */
export const COLUMN_LIST_SEPARATOR = ', ';

/** Display coercion for an `unknown` metadata value. Non-primitives are absent. */
function coerceBindingValue(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed === '' ? null : trimmed;
  }
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : null;
  if (typeof value === 'boolean') return String(value);
  // Objects, arrays, functions, symbols: a header slot cannot render them, and
  // `String(value)` would render `[object Object]` — which is worse than absent.
  return null;
}

/** The first binding in `paths` that resolves, or `null`. */
function firstResolved(
  entity: Entity | undefined,
  paths: Array<string | undefined>
): string | null {
  for (const path of paths) {
    const value = resolveBinding(entity, path);
    if (value !== null) return value;
  }
  return null;
}

/** The first value from a list of conventional metadata keys, or `null`. */
export function resolveFirstMetadataKey(
  entity: Entity | undefined,
  keys: readonly string[]
): string | null {
  return firstResolved(entity, [...keys]);
}

// Header value display

/** A full ISO 8601 instant, as a pipeline writes one (`2026-12-11T19:00:00.161Z`). */
const ISO_INSTANT_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})$/;
/** Midnight UTC is how the wire widens a calendar day, so it is shown as that day. */
const UTC_MIDNIGHT_RE = /T00:00:00(?:\.0+)?Z$/;

/**
 * A resolved header value as a reader should see it.
 *
 * Only one shape is rewritten: a machine timestamp, which a subtitle or badge otherwise
 * prints verbatim (`2026-12-11T19:00:00.161Z`). It becomes the viewer's local date and
 * time, or the calendar day when the value is a day widened to midnight UTC (the rule
 * `formatReleaseDate` owns). Every other value is returned as entered.
 */
export function displayHeaderValue(value: string): string {
  if (!ISO_INSTANT_RE.test(value)) return value;
  const formatted = UTC_MIDNIGHT_RE.test(value) ? formatReleaseDate(value) : formatDateTime(value);
  return formatted || value;
}

/**
 * Whether a binding would restate the analysis status the header already shows.
 *
 * An entity analysed from a live source carries `analysisStatus` (`live` / `final`), and
 * every surface that draws its header or card also draws the labelled status badge from
 * that same field. A view that binds the field as a subtitle part or a badge then printed
 * the fact twice, once raw (`final`) and once labelled ("Final"). The badge is the better
 * statement (it is translated, and it carries the closed-early reason), so the raw copy is
 * the one dropped. Keyed on the field NAME, not the value, so another field that happens
 * to hold the word `final` is untouched.
 */
function restatesAnalysisStatus(entity: Entity | undefined, path: string): boolean {
  const field = path.slice(path.lastIndexOf('.') + 1);
  return field === 'analysisStatus' && readAnalysisStatus(entity) !== null;
}

// Title

/**
 * The page title.
 *
 * `typeLabel` is the last resort and is the "a type with no Block falls back to
 * type-name identity": with no binding, no Block pointer and no `name`, the type's
 * own label is the only honest thing left to show. It is never blank.
 */
export function resolveTitle(
  entity: Entity | undefined,
  header: ViewHeader | undefined,
  presentation: EntityTypePresentation | null,
  typeLabel: string
): string {
  const bound = firstResolved(entity, [header?.titleBinding, presentation?.titleField]);
  if (bound !== null) return bound;
  const name = entity?.name?.trim();
  if (name) return name;
  return typeLabel;
}

// Composite subtitle

/**
 * The ordered composite subtitle, joined by {@link SUBTITLE_SEPARATOR}.
 *
 * Two rules that are easy to get wrong and are therefore stated as code:
 *
 * - a MIDDLE binding that misses must not leave a dangling separator — the
 *   misses are dropped and only the survivors are joined, so
 *   `[hit, miss, hit]` is `a · c`, never `a ·  · c`;
 * - if EVERY binding misses the result is `null`, so the caller renders no
 *   subtitle ELEMENT at all rather than an empty one.
 *
 * `header.subtitleBindings` wins wholesale when present: the Block stays
 * single-field and the view extends it (DESIGN), so the authored ordered list
 * replaces the seed rather than appending to it — otherwise the seed would
 * silently reappear in a list the author curated.
 *
 * A part that only restates the analysis-status badge is dropped (see
 * {@link restatesAnalysisStatus}). `formatPart` is how a caller that shows the text as is
 * (the page header) makes a machine timestamp readable; a caller with its own typed
 * formatter (the card) omits it and receives the raw values.
 */
export function resolveSubtitle(
  entity: Entity | undefined,
  header: ViewHeader | undefined,
  presentation: EntityTypePresentation | null,
  formatPart?: (value: string) => string
): string | null {
  const authored = header?.subtitleBindings;
  const paths =
    authored && authored.length > 0
      ? authored
      : presentation?.subtitleField
        ? [presentation.subtitleField]
        : [];
  const parts: string[] = [];
  for (const path of paths) {
    if (restatesAnalysisStatus(entity, path)) continue;
    const value = resolveBinding(entity, path);
    if (value !== null) parts.push(formatPart ? formatPart(value) : value);
  }
  return parts.length === 0 ? null : parts.join(SUBTITLE_SEPARATOR);
}

// Thumbnail

/**
 * The header image URL, or `null` to mean "render the monogram".
 *
 * The last arm reads `entity.thumbnail`, which the API now resolves server-side
 * as: explicit key art (the type's `thumbnailField` binding) → the PRIMARY
 * ASSET's projection thumbnail → absent. That is what makes an entity whose
 * only image is a linked asset render that asset here without any authored
 * binding — the primary asset is the key-art fallback.
 *
 * One key-art value is NOT an image: `MAP_KEY_ART` (`model/keyArt.ts`), the curator choosing the
 * entity's own map. It resolves to `null` here — there is no URL to draw — and the
 * server, seeing the same value, resolves `entity.thumbnail` to `null` too rather
 * than falling through to the primary asset. So the chain stops, which is the
 * choice's whole point; {@link keyArtIsMap} is how a caller learns WHY it stopped.
 */
export function resolveThumbnail(
  entity: Entity | undefined,
  header: ViewHeader | undefined,
  presentation: EntityTypePresentation | null
): string | null {
  const resolved = firstResolved(entity, [
    header?.thumbnailBinding,
    presentation?.thumbnailField,
    'thumbnail',
  ]);
  return isMapKeyArt(resolved) ? null : resolved;
}

/**
 * Whether the entity's key art is the explicit MAP choice (`MAP_KEY_ART`).
 *
 * Read off the same two authored pointers `resolveThumbnail` consults FIRST —
 * never off the server's `thumbnail`, which the server has already nulled for this
 * value. A `true` here is a curator's decision, distinct from the card's
 * imageless-location default (a map only because nothing else exists): the header
 * honours the decision and ignores the default, because the detail page already
 * renders the real interactive map beside it.
 */
export function keyArtIsMap(
  entity: Entity | undefined,
  header: ViewHeader | undefined,
  presentation: EntityTypePresentation | null
): boolean {
  return isMapKeyArt(authoredKeyArt(entity, header, presentation));
}

/**
 * The key-art value a person AUTHORED — the two pointers `resolveThumbnail` consults
 * first — verbatim (including `MAP_KEY_ART`), or `null` when neither resolves.
 *
 * Deliberately excludes the server's `thumbnail`, which may be the primary asset's
 * projection thumbnail rather than anyone's choice.
 */
export function authoredKeyArt(
  entity: Entity | undefined,
  header: ViewHeader | undefined,
  presentation: EntityTypePresentation | null
): string | null {
  return firstResolved(entity, [header?.thumbnailBinding, presentation?.thumbnailField]);
}

// Badges

/** One rendered badge. `kind` separates the two sources — see the module doc. */
export interface HeaderBadge {
  /** Stable key: the binding path, or the state field name. */
  id: string;
  /** Display text. Author/metadata-sourced for `bound`, i18n for `state`. */
  text: string;
  kind: 'bound' | 'state';
  /** Which state chip this is, for tone. `undefined` for bound badges. */
  state?: 'status' | 'origin' | 'confidence';
}

/**
 * Resolved `badgeBindings`, in order, misses dropped.
 *
 * The state chips are NOT here: they need i18n and a tone, so the component
 * builds them (see {@link entityStateChips} for the values it uses). Splitting
 * the pure half out keeps the ordering and the miss-dropping table-testable.
 */
export function resolveBoundBadges(
  entity: Entity | undefined,
  header: ViewHeader | undefined
): HeaderBadge[] {
  const badges: HeaderBadge[] = [];
  for (const path of header?.badgeBindings ?? []) {
    if (restatesAnalysisStatus(entity, path)) continue;
    const text = resolveBinding(entity, path);
    if (text !== null) badges.push({ id: path, text: displayHeaderValue(text), kind: 'bound' });
  }
  return badges;
}

/** The state-chip inputs the design system's badge row carries alongside the bound badges. */
export interface EntityStateChips {
  /** Present unless the entity is `active` — an active entity needs no chip. */
  status: Entity['status'] | null;
  /** `manual` / `workflow`, when known. */
  origin: NonNullable<Entity['origin']> | null;
  /** 0–1 confidence, when the entity carries one. */
  confidence: number | null;
}

/**
 * The three state chips, derived from top-level `Entity` fields.
 *
 * `status === 'active'` renders NO chip: "active" is the unremarkable case and a
 * chip for it would be noise on every page. `inactive` / `deprecated` are the
 * states worth surfacing.
 */
export function entityStateChips(entity: Entity | undefined): EntityStateChips {
  return {
    status: entity && entity.status !== 'active' ? entity.status : null,
    origin: entity?.origin ?? null,
    confidence:
      typeof entity?.confidence === 'number' && Number.isFinite(entity.confidence)
        ? entity.confidence
        : null,
  };
}

// Monogram

/**
 * Up-to-two-character initials for an ENTITY name.
 *
 * Deliberately not `shared/utils/initials.getInitials(displayName, email)`: that
 * one is user-avatar specific — its second argument is an email address and its
 * final fallback is `'?'`, both meaningless for an entity. This variant takes the
 * type LABEL as its fallback source instead, so a nameless entity still shows
 * something derived from what it is ("Location" → `LO`) rather than a question
 * mark. Two words → first letters of first and last; one word → its first two
 * characters.
 *
 * Non-alphanumeric leading characters are skipped, so `"«Le Mans»"` yields `LM`
 * rather than `«L`.
 */
export function entityMonogram(name: string | null | undefined, typeLabel: string): string {
  const source = (name ?? '').trim() || typeLabel.trim();
  const words = source
    .split(/[\s\-_/]+/)
    .map((word) => word.replace(/[^\p{L}\p{N}]/gu, ''))
    .filter(Boolean);
  if (words.length === 0) return '';
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[words.length - 1][0]).toUpperCase();
}

// Aspect

/**
 * Tailwind `aspect-[…]` class per preset.
 *
 * A literal map, not interpolation: Tailwind cannot see a computed class name and
 * this repo has no safelist, so `aspect-[${ratio}]` would never be generated.
 */
const ASPECT_CLASS: Record<NonNullable<ViewSectionStyle['aspect']>, string> = {
  '16:9': 'aspect-[16/9]',
  '16:10': 'aspect-[16/10]',
  '4:5': 'aspect-[4/5]',
  '2:3': 'aspect-[2/3]',
};

/**
 * The aspect class for the header's identity image.
 *
 * **Read from the definition, never hardcoded per type.** the design system's Person rail is
 * 4:5 and its Episode/Location images are 16/10, but that is the *seeded aspect
 * preset* for those views, not a rule about people — a tenant may author either
 * on any type. `header.aspect` is the authoring channel; the platform default is
 * {@link DEFAULT_KEY_ART_ASPECT}.
 */
export function keyArtAspectClass(header: ViewHeader | undefined): string {
  return ASPECT_CLASS[header?.aspect ?? DEFAULT_KEY_ART_ASPECT];
}

/** The minimap's fixed 16/9 (DESIGN) — not author-configurable. */
export const MINIMAP_ASPECT_CLASS = ASPECT_CLASS['16:9'];

// Breadcrumb toggle

/**
 * Whether the breadcrumb renders.
 *
 * The contract's `breadcrumb: {default: true}` is a JSON-SCHEMA ANNOTATION — no
 * validator in this stack applies defaults, so a body that omits it arrives with
 * `undefined`. Defaulted here, the same trap `resolveArrangement` already
 * documents for `arrangement`.
 */
export function isBreadcrumbEnabled(header: ViewHeader | undefined): boolean {
  return header?.breadcrumb !== false;
}
