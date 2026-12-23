/**
 * The entity card's content, derived from the Presentation Block ALONE.
 *
 * ## Why this is a pure function and not a component
 *
 * The rule is *"cards for different types render visibly differently with **no per-type card
 * code**"*. Before this, per-type rendering was a hardcoded registry — six slugs mapped to
 * six header components (`shared/components/cards/families/entity-headers/index.ts`), with a
 * `DefaultHeader` for everything else. That is per-type card code by definition: a tenant who
 * authors a type in the Schema Builder gets the generic fallback no matter what they
 * configured, and the six privileged types look different because someone wrote them, not
 * because their Block says so.
 *
 * So the difference has to come from DATA. One card component reads one model; the model is
 * computed here from the type's Block and the entity's values. `series` and `episode` look
 * different because their Blocks differ, and a tenant type authored this afternoon gets the
 * same treatment as `person` without a line of code.
 *
 * ## The rules that are easy to get wrong
 *
 * **Columns keep the author's SLOTS, and a miss renders as a dash.** The first
 * {@link MAX_SUMMARY_COLUMNS} entries of `listColumns` are taken in the author's order and
 * every one of them produces a column, resolved or not. *Rejected:* taking the first three
 * that resolve — that makes two entities of the same type show different columns, so the grid
 * stops being scannable, which is the entire purpose of summary columns. Alignment across
 * cards is the feature; a dash is the honest way to say "this one has no value".
 *
 * **The order is never re-derived.** `listColumns` order is the only thing that field says.
 *
 * **A missing thumbnail is not an error state.** `resolveThumbnail` is a miss for almost every
 * entity today — `GET /entities` emits no thumbnail at all and the Block's `thumbnailField`
 * has to resolve against `metadata`. The monogram is the DOCUMENTED default, not a fallback
 * from failure, which is why the model always carries one and the component never waits to
 * find out.
 */

import type { BadgeVariant } from '@/shared/components/ui/primitives';
import type { AssetCardData } from '@/shared/components/cards/types';
import type { EntityTypePresentation } from '../api';
import type { FieldFormat } from '@/shared/utils/fieldValue';
import { humanizeFieldName } from '../components/entity-metadata-model';
import type { Entity } from '../types';
import { readAnalysisStatus, type AnalysisStatusInfo } from './analysisStatus';
import { edgeTimeToSeconds, type EdgePartSeconds } from '@/shared/utils/edgeTime';
import { interviewSpanOf } from './interviewSpan';
import {
  STACKED_HEADER_METADATA_KEYS,
  authoredKeyArt,
  entityMonogram,
  resolveBinding,
  resolveColumnValue,
  resolveSubtitle,
  resolveThumbnail,
  resolveTitle,
} from '../view-renderer/headerBindings';

/**
 * The card shows at most three summary columns.
 *
 * Three fits the narrowest card in the grid (`grid-cols-1` on mobile
 * through `xl:grid-cols-4`) without wrapping, and a card is a glance surface — a fourth
 * column is a table, and the surface has a table view for that.
 */
export const MAX_SUMMARY_COLUMNS = 3;

/** One summary column: what the author named, what to label it, and what it resolved to. */
export interface EntityCardColumn {
  /** The binding path the author named. Stable key — never the index. */
  id: string;
  /** Human label derived from the field name (`airDate` → `Air date`). */
  label: string;
  /**
   * The resolved value, or `null` for a miss.
   *
   * `null` is rendered, not skipped: the column keeps its slot so cards of the same type
   * line up. See the module doc.
   */
  value: string | null;
}

/**
 * Turn one resolved column value into what the card should DISPLAY.
 *
 * Passed in rather than applied here for the same reason `typeLabel` is: this module
 * stays free of i18n and of the catalog. The caller owns the vocabulary, so a raw
 * enum like `human_person` becomes "Person" without this module knowing that
 * identity kinds exist.
 *
 * Returning `null` (or the value unchanged) is fine — a formatter is a display
 * refinement, never a filter, so it must not be able to remove a column's slot.
 */
export type EntityValueFormatter = (path: string, value: string, format?: FieldFormat) => string;

/**
 * The catalog type and unit of the field a column path names. A dotted `namespace.field` path
 * is looked up by its last segment, the reduction the column label uses.
 */
function columnFormat(
  presentation: EntityTypePresentation | null,
  path: string
): FieldFormat | undefined {
  const field = path.includes('.') ? (path.split('.').pop() ?? path) : path;
  return presentation?.fieldFormats?.[field];
}

/** The playable kinds — the card media registry entries an entity card may arm. */
const PLAYABLE_ART_KINDS = new Set(['video', 'audio']);

/** A WGS-84 point for map art. */
export interface EntityCardCoordinates {
  lat: number;
  lon: number;
}

/** What kind of media the card's art slot renders. */
export interface EntityCardArt {
  /**
   * `image` — the thumbnail (or monogram) exactly as always; `video`/`audio` —
   * the primary asset's poster with the pooled inline player armed over it;
   * `map` — a static basemap render centred on the entity's coordinates (for a
   * `location` it beats a linked photo/video unless a person picked the key art;
   * for any other type it only ever replaces the monogram).
   */
  kind: 'image' | 'video' | 'audio' | 'map';
  /**
   * The primary asset behind playable art — the id the player resolves
   * playback from (`POST /assets/{id}/resolve`, lazily, per armed card).
   * `null` for `image` and `map`.
   */
  assetId: string | null;
  /** The map centre — set only for `kind: 'map'`. */
  coordinates?: EntityCardCoordinates;
  /**
   * The place's extent (`[west, south, east, north]`) when the lookup stored one —
   * set only for `kind: 'map'`.
   *
   * Without it a country card renders its representative POINT at a fixed
   * street-level zoom, which is how "United States" came out as a picture of
   * Washington DC while the detail page's map (which already fits the extent) showed
   * the country. The card fits the same box.
   */
  extent?: number[] | null;
  /**
   * Seconds into the primary asset the player is cued to — set only for playable
   * art whose entity carries a timed `primaryAssetEdge` (the interview's
   * `startTime` on its `contains-interview` edge). Absent means the file's start.
   */
  cueSeconds?: number;
  /** The end of the entity's range on that edge (an interview's end), in seconds. */
  cueEndSeconds?: number;
  /** A joined interview's parts, in seconds. */
  cueParts?: EdgePartSeconds[];
  /**
   * Where the marked range begins when the cue is later: an interview's art is cued at
   * the guest's first turn, and its range still starts at the interview's start.
   */
  cueRangeStartSeconds?: number;
  /** The guest's first turn, marked "guest joins" on the player's bar. */
  cueGuestSeconds?: number;
  /** `story` for a story's art (its bar is labelled as a story); absent otherwise. */
  cueRangeKind?: 'story';
}

const IMAGE_ART: EntityCardArt = { kind: 'image', assetId: null };

/**
 * Types whose CARD defaults to the map over a linked asset.
 *
 * For a location the place itself is the most identifying picture; a linked photo
 * or video is usually footage shot THERE, which says less about which place this
 * card is. Only the two seeded place types: `location` and `production-location` (a real
 * place a production uses, whose linked assets are its plates and scout photos). Every
 * other type keeps "a photo beats the map", with the map replacing only the monogram.
 */
const MAP_DEFAULT_TYPE_SLUGS: ReadonlySet<string> = new Set(['location', 'production-location']);

/**
 * Whether a person chose this entity's key art (image or the map sentinel).
 *
 * Two signals, because the two list modes carry different shapes:
 * - browse rows carry `metadata`, so the Block's `thumbnailField` binding is read
 *   directly — the same value the server's key-art arm reads;
 * - search rows carry no `metadata`, and the server returns curated key art as a
 *   `thumbnail` WITHOUT a `thumbnailAssetType` (only primary-asset art is typed).
 */
function hasManualKeyArt(entity: Entity, presentation: EntityTypePresentation | null): boolean {
  if (authoredKeyArt(entity, undefined, presentation) !== null) return true;
  return Boolean(entity.thumbnail) && !entity.thumbnailAssetType;
}

/**
 * Decide the card art's kind from the server-resolved facts.

 * The server resolves art with the SAME precedence the card displays (key art →
 * primary asset → nothing) and stamps `thumbnailAssetType` only when the art
 * came from the primary asset — so a non-null playable type is the whole
 * signal. Two guards keep the client honest about its own overrides:
 *
 * - the displayed thumbnail must be the SERVER's (or absent): if a client-side
 *   binding produced a different image, a curated still won and arming a
 *   player over it would play a video behind someone's chosen photo;
 * - a playable kind without a `primaryAssetId` has nothing to resolve playback
 *   from, so it degrades to `image` rather than an armed player that can never
 *   start.
 *
 * A playable kind with a NULL thumbnail is deliberate: a video whose poster the
 * pipeline has not produced yet renders the type placeholder and still plays —
 * better art than a monogram.
 */
export function entityCardArt(entity: Entity, thumbnail: string | null): EntityCardArt {
  const type = entity.thumbnailAssetType;
  if (
    !type ||
    !PLAYABLE_ART_KINDS.has(type) ||
    !entity.primaryAssetId ||
    (thumbnail !== null && thumbnail !== (entity.thumbnail ?? null))
  ) {
    return IMAGE_ART;
  }
  // The edge, not the entity's own metadata: WHERE in the asset this entity is
  // belongs to the link between them, and both routes resolve it from exactly that
  // edge — the detail route per entity, the list route from the same art batch. An
  // entity whose edge carries no position (a `mentions` row) has no cue and plays
  // from the top, which is what every card did before.
  const cue = edgeTimeToSeconds(entity.primaryAssetEdge?.startTime);
  const end = edgeTimeToSeconds(entity.primaryAssetEdge?.endTime);
  // An interview's (or a story's) parts and guest start, when the span is in this asset.
  const span = interviewSpanOf(entity);
  const sameAsset = span !== null && span.assetId === entity.primaryAssetId;
  const parts = sameAsset && span.parts.length > 0 ? span.parts : null;
  return {
    kind: type as 'video' | 'audio',
    assetId: entity.primaryAssetId,
    ...cueFields(cue, end, parts, {
      guest: sameAsset ? span.guestStartSeconds : null,
      kind: sameAsset && span.kind === 'story' ? 'story' : undefined,
    }),
  };
}

/** What {@link cueFields} reads beside the cue, end and parts. */
export interface CueFieldOptions {
  /** The guest's first turn: the art is cued there, its range still starts at `cue`. */
  guest?: number | null;
  /** `story` labels the player's bar as a story. */
  kind?: 'story';
}

/**
 * The art's cue, end and parts; nothing for a start at or before the asset's top (an end with no start at all keeps the end).
 *
 * With a guest start strictly inside `(cue, end)` the cue moves to the guest start and
 * `cueRangeStartSeconds` keeps the range's own start, so the card and hero players open at
 * the guest and mark the whole range with a "guest joins" mark.
 */
export function cueFields(
  cue: number | null,
  end: number | null,
  parts: EdgePartSeconds[] | null,
  options: CueFieldOptions = {}
): Pick<
  EntityCardArt,
  | 'cueSeconds'
  | 'cueEndSeconds'
  | 'cueParts'
  | 'cueRangeStartSeconds'
  | 'cueGuestSeconds'
  | 'cueRangeKind'
> {
  // An end with no start at all is a span from the top of the file: keep the end.
  if (cue === null) return end !== null && end > 0 ? { cueEndSeconds: end } : {};
  if (!(cue > 0)) return {};
  const hasEnd = end !== null && end > cue;
  const guest = options.guest;
  const guestInside =
    typeof guest === 'number' && Number.isFinite(guest) && guest > cue && (!hasEnd || guest < end);
  return {
    cueSeconds: guestInside ? guest : cue,
    ...(hasEnd ? { cueEndSeconds: end } : {}),
    ...(hasEnd && parts && parts.length > 0 ? { cueParts: parts } : {}),
    ...(guestInside ? { cueRangeStartSeconds: cue, cueGuestSeconds: guest } : {}),
    ...(options.kind ? { cueRangeKind: options.kind } : {}),
  };
}

const LAT_BOUND = 90;
const LON_BOUND = 180;

/** A finite number inside `[-bound, bound]`, or `null`. Strings parse; booleans refuse. */
function finiteCoordinate(value: unknown, bound: number): number | null {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed === '' ? null : finiteCoordinate(Number(trimmed), bound);
  }
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return value >= -bound && value <= bound ? value : null;
}

/** A `{lat, lon}` pair out of a candidate value, or `null`. */
function latLonOf(value: unknown): EntityCardCoordinates | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null;
  const payload = value as Record<string, unknown>;
  const lat = finiteCoordinate(payload.lat, LAT_BOUND);
  const lon = finiteCoordinate(payload.lon, LON_BOUND);
  return lat === null || lon === null ? null : { lat, lon };
}

/**
 * The first valid compiled-geoPoint value in the entity's metadata, or `null`.
 *
 * A CARD has no authored view and no capabilities document, so unlike the
 * detail page's `geoPointOf` it cannot ask which fields are geo-CLASSIFIED. It
 * doesn't need to: the compiled geoPoint contract is an object with `lat` +
 * `lon` members (`schema/domain/compiler.py` — `latitude`/`longitude`/`lng`
 * were the removed legacy string convention's spellings and are not matched
 * anywhere in the renderer any more), and a valid
 * WGS-84 pair under those exact keys is unambiguous whatever the field is
 * named. Namespaces and fields walk in sorted order — the same deterministic
 * order the backend's binding scan uses — so two candidate points resolve the
 * same way on every render.
 */
export function entityCardCoordinates(entity: Entity): EntityCardCoordinates | null {
  return entityCardPlace(entity)?.coordinates ?? null;
}

/**
 * The card's map point AND the extent stored beside it, or `null`.
 *
 * The extent is read from the SAME namespace the point came from: `mapView` describes
 * that namespace's place, and pulling it from a different one would fit the map to a
 * box that does not belong to the plotted point.
 */
export function entityCardPlace(
  entity: Entity
): { coordinates: EntityCardCoordinates; extent: number[] | null } | null {
  const metadata = entity.metadata;
  if (!metadata) return null;
  for (const key of Object.keys(metadata).sort()) {
    const value = metadata[key];
    const flat = latLonOf(value);
    // A point found at the TOP level has no owning namespace, so no extent either.
    if (flat) return { coordinates: flat, extent: null };
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
      const namespace = value as Record<string, unknown>;
      for (const field of Object.keys(namespace).sort()) {
        const nested = latLonOf(namespace[field]);
        if (nested) {
          const raw = namespace.mapView;
          const extent =
            Array.isArray(raw) && raw.length === 4 && raw.every((n) => Number.isFinite(Number(n)))
              ? raw.map(Number)
              : null;
          return { coordinates: nested, extent };
        }
      }
    }
  }
  return null;
}

/**
 * Project playable art onto the shared card media model, or `null` when the art
 * is not playable.
 *
 * The card media registry (`MediaRenderer` → `VideoRenderer`/`AudioRenderer`)
 * renders `AssetCardData`; this is the SMALLEST truthful projection of an
 * entity's art onto it. `id` is the primary asset — the id the player resolves
 * playback from — and `mediaUrl` is deliberately absent so the renderer takes
 * its lazy-resolve path (`POST /assets/{id}/resolve`), the one source of truth
 * for what is playable right now. The date/size fields are display-only slots
 * no media renderer reads; they are empty, not fabricated.
 *
 * Shared by the entity CARD media slot and the detail-page HEADER key art, so
 * the two surfaces can never project the same art differently.
 */
export function playableArtData(
  art: EntityCardArt,
  title: string,
  thumbnail: string | null
): AssetCardData | null {
  if ((art.kind !== 'video' && art.kind !== 'audio') || !art.assetId) return null;
  return {
    id: art.assetId,
    filename: title,
    fileType: '',
    dateCreated: '',
    dateModified: '',
    type: art.kind,
    thumbnail: thumbnail ?? undefined,
    ...(art.cueSeconds !== undefined ? { cueSeconds: art.cueSeconds } : {}),
    ...(art.cueEndSeconds !== undefined ? { cueEndSeconds: art.cueEndSeconds } : {}),
    ...(art.cueParts !== undefined ? { cueParts: art.cueParts } : {}),
    ...(art.cueRangeStartSeconds !== undefined
      ? { cueRangeStartSeconds: art.cueRangeStartSeconds }
      : {}),
    ...(art.cueGuestSeconds !== undefined ? { cueGuestSeconds: art.cueGuestSeconds } : {}),
    ...(art.cueRangeKind !== undefined ? { cueRangeKind: art.cueRangeKind } : {}),
  };
}

/** {@link playableArtData} over a whole card model — the card media slot's call shape. */
export function artAssetCardData(model: EntityCardModel): AssetCardData {
  return (
    playableArtData(model.art, model.title, model.thumbnail) ?? {
      id: model.art.assetId ?? '',
      filename: model.title,
      fileType: '',
      dateCreated: '',
      dateModified: '',
      type: model.art.kind as 'video' | 'audio',
      thumbnail: model.thumbnail ?? undefined,
    }
  );
}

/** Everything one card renders. No component reads an entity or a Block directly. */
export interface EntityCardModel {
  /** The entity id — the card's link target and React key. */
  id: string;
  /** The type slug: what the identity tint, icon and chip are keyed on. */
  typeSlug: string;
  /** Never blank. Falls back through the Block, then `name`, then the type label. */
  title: string;
  /** `null` means render no subtitle ELEMENT, not an empty one. */
  subtitle: string | null;
  /**
   * The entity's `description` (flat or in its own-type namespace), or `null`/absent for
   * none — see {@link cardDescription}. Optional because the ancestry chain carries no
   * description at all, so an absent one is the honest value there.
   */
  description?: string | null;
  /** An image URL, or `null` to mean "render the monogram" — the documented default. */
  thumbnail: string | null;
  /**
   * What KIND of media the card's art is — see {@link entityCardArt}.
   *
   * `image` renders the thumbnail/monogram exactly as before; `video`/`audio`
   * route the media slot through the shared card media registry, so the poster
   * arms the same pooled inline player asset cards use.
   */
  art: EntityCardArt;
  /** Initials for the monogram. Always present, so the fallback needs no second pass. */
  monogram: string;
  /** At most {@link MAX_SUMMARY_COLUMNS}, in the author's order, misses included. */
  columns: EntityCardColumn[];
  /**
   * How much to trust the name, or `null` for a type with no identity model.
   *
   * A badge rather than a column because it qualifies the TITLE — a list of People
   * necessarily mixes confirmed names with machine guesses, and rendering the two
   * identically is how an unreviewed guess starts looking like a decision. The
   * variant is a string, not a node, so this stays a data model (see
   * `components/identity-labels.ts`, written for exactly this projection).
   */
  verification: { text: string; variant: BadgeVariant } | null;
  /**
   * Live or final, for an interview analysed from a live source; absent or
   * `null` for every other entity. Untranslated: the card's badge component words it.
   */
  analysisStatus?: AnalysisStatusInfo | null;
}

/**
 * Identity strings for one card, already translated.
 *
 * Passed in rather than derived here for the same reason `typeLabel` is: this module
 * stays free of the catalog and of i18n. `kindLabel` becomes the subtitle when the
 * type's Block names none — the identity kind is the most useful thing to know about
 * a Person row at a glance, and a type whose Block DOES name a subtitle keeps it, so
 * the Block still wins and this remains a fallback rather than an override.
 */
export interface EntityCardIdentityLabels {
  kindLabel: string | null;
  verification: { text: string; variant: BadgeVariant } | null;
}

/**
 * Build one card's model.
 *
 * @param entity - The list item. Its `metadata` is namespace-keyed, which is why every read
 *   goes through `resolveBinding` rather than a property access.
 * @param presentation - The type's projected Block, or `null` when it has none. `null` is a
 *   real case and not a defect: the card then shows the type-name identity with no columns.
 * @param typeLabel - The type's display label, used as the title's last resort and as the
 *   monogram's fallback source. Resolved by the caller from the catalog so this function
 *   stays free of the catalog.
 */
export function entityCardModel(
  entity: Entity,
  presentation: EntityTypePresentation | null,
  typeLabel: string,
  identityLabels?: EntityCardIdentityLabels,
  formatValue?: EntityValueFormatter,
  visibleColumns?: readonly string[] | null
): EntityCardModel {
  // `undefined` for the ViewHeader argument throughout: a CARD has no authored view. The
  // resolvers take the header first by design (a view extends the Block), and passing
  // undefined is what makes this the Block-only path the AC asks for.
  const title = resolveTitle(entity, undefined, presentation, typeLabel);
  const columns = summaryColumns(entity, presentation, formatValue, visibleColumns);
  let thumbnail = resolveThumbnail(entity, undefined, presentation);

  // Art precedence:
  // - a LOCATION with a valid point: manually picked key art → map → linked asset →
  //   monogram. The map beats the linked photo/video; only a person's pick beats it.
  // - every other type: a real image/playable primary always beats the map — the
  //   map only replaces the MONOGRAM.
  //
  // The curator's explicit map choice (`MAP_KEY_ART` in the key-art field) arrives
  // here through that same door rather than a new one: `resolveThumbnail` reads it
  // as `null`, and the server — seeing the same value — skips the primary asset and
  // stamps no `thumbnailAssetType`. So the photos are gone and the map wins.
  let art = entityCardArt(entity, thumbnail);
  const mapByDefault =
    MAP_DEFAULT_TYPE_SLUGS.has(entity.entityTypeId) && !hasManualKeyArt(entity, presentation);
  if (mapByDefault || (art.kind === 'image' && thumbnail === null)) {
    const place = entityCardPlace(entity);
    if (place) {
      art = { kind: 'map', assetId: null, coordinates: place.coordinates, extent: place.extent };
      // The map REPLACES the linked asset's art, so its thumbnail is dropped too: the
      // map's loading/failure floor stays the monogram rather than the photo.
      thumbnail = null;
    }
  }

  const subtitle = cardSubtitle(
    entity,
    presentation,
    columns,
    identityLabels?.kindLabel ?? null,
    formatValue
  );

  return {
    id: entity.id,
    typeSlug: entity.entityTypeId,
    title,
    subtitle,
    description: cardDescription(
      resolveBinding(entity, STACKED_HEADER_METADATA_KEYS.description),
      title,
      subtitle
    ),
    thumbnail,
    art,
    // Built from the RESOLVED title, not from `entity.name`: the title is what the card
    // shows, and a monogram taken from a different string than the one beside it reads as a
    // bug even when both are individually correct.
    monogram: entityMonogram(title, typeLabel),
    columns,
    verification: identityLabels?.verification ?? null,
    analysisStatus: readAnalysisStatus(entity),
  };
}

/**
 * The card's description line, or `null` when there is nothing new to say.
 *
 * Read through the same `description` convention the detail page's header uses, so a live
 * interview's summary (written into `entity.interview`, mirrored flat) and a person's
 * one-sentence description reach the card without a per-type rule. Dropped when it only
 * repeats the title or the subtitle: a pipeline that has not summarized yet stores the
 * interview's short boundary line, which is often the title itself, and a card that says
 * the same thing twice reads as a bug.
 *
 * Exported so the relationship section's counterpart cards apply the identical rule.
 */
export function cardDescription(
  description: string | null | undefined,
  title: string,
  subtitle: string | null
): string | null {
  const text = description?.trim() ?? '';
  if (text === '' || text === title.trim() || text === subtitle?.trim()) return null;
  return text;
}

/**
 * The subtitle line: the Block's, then the identity kind — and NOTHING when a labelled row
 * already says it.
 *
 * Two rules, both learned from what the seeded `person` type actually renders
 * (`subtitleField: identityKind`, `listColumns: [name, identityKind, verificationState,
 * aliases]`):
 *
 * **It goes through the formatter.** A subtitle is a raw binding read like any column, so
 * without this the card's most prominent secondary line was the literal `human_person`
 * while the row below it, formatted, read "Person". Same field, same card, two spellings —
 * and the unfriendly one in the larger slot.
 *
 * **It is dropped when its field is also a rendered column.** The row says the same thing
 * with a term beside it, so keeping both makes the card read "Person / Identity kind
 * Person". This is the `titleField` rule (see {@link summaryColumns}) pointed the other
 * way: there, the chrome wins and the row goes; here the row wins and the chrome goes,
 * because a labelled pair is strictly more informative than a bare line. A type whose
 * Block names a subtitle it does NOT list as a column keeps it, so this suppresses
 * duplication rather than the feature.
 *
 * The identity-kind fallback is not second-guessed: it only applies when the Block names no
 * subtitle at all, in which case there is no column to collide with.
 *
 * `null` (never `''`) keeps the documented contract that the component renders no subtitle
 * ELEMENT — an empty one would push every sibling card's rows out of alignment.
 */
function cardSubtitle(
  entity: Entity,
  presentation: EntityTypePresentation | null,
  columns: EntityCardColumn[],
  kindLabel: string | null,
  formatValue?: EntityValueFormatter
): string | null {
  const field = presentation?.subtitleField ?? null;
  if (field !== null && columns.some((column) => column.id === field)) return null;

  const authored = resolveSubtitle(entity, undefined, presentation);
  if (authored === null) return kindLabel;
  return field === null
    ? authored
    : (formatValue?.(field, authored, columnFormat(presentation, field)) ?? authored);
}

/**
 * The column paths a type's card CAN show — the author's `listColumns` minus the one the
 * title already renders.
 *
 * The Fields dropdown's row list, and the definition of "all" for
 * {@link summaryColumns}' `visibleColumns`. Exported so the dropdown cannot drift from
 * what the card actually renders: if this and the card disagreed, the dropdown would offer
 * a checkbox that does nothing, or hide a row the user cannot get back.
 */
export function entityCardColumnPaths(presentation: EntityTypePresentation | null): string[] {
  const titleField = presentation?.titleField ?? 'name';
  return (presentation?.listColumns ?? []).filter((path) => path !== titleField);
}

/**
 * The card's summary rows — the author's columns, minus the one the title already shows.
 *
 * Two rules beyond "take the author's order":
 *
 * **The title's own field is dropped.** A Block that names its `titleField` in
 * `listColumns` (the seeded `person` type names `name` in both) would otherwise render the
 * entity's name twice — once as the card title and again as a labelled row. Asset cards
 * solve the identical problem the identical way: `filename` is a visible FIELD that
 * renders as the title rather than as a row (`CardMetadata` filters it out).
 *
 * **The drop happens BEFORE the cap**, so removing the title's field promotes the next
 * authored column into the freed slot instead of leaving the card a row short. For
 * `person` (`name, identityKind, verificationState, aliases`) that is the difference
 * between showing two rows and showing three.
 *
 * ## `visibleColumns`, and why it defeats the cap
 *
 * `null`/`undefined` means "the user has expressed no preference": the card takes the
 * author's first {@link MAX_SUMMARY_COLUMNS}, which is the glanceability default.
 *
 * A non-null list is an EXPLICIT choice from the Fields dropdown, and it is honoured in
 * full — filtered to the author's order, but NOT capped. That asymmetry is deliberate and
 * copied from the asset card, whose `CardMetadata` says it outright: *"visibility is
 * controlled explicitly via the Fields dropdown, never silently truncated by card size"*.
 * Capping an explicit selection would silently discard a choice the user just made, which
 * is worse than a tall card they asked for. An empty list therefore means "no rows",
 * because the user unchecked everything — not "fall back to the default".
 *
 * Exported so the slot rules have somewhere to be tested on their own.
 */
export function summaryColumns(
  entity: Entity | undefined,
  presentation: EntityTypePresentation | null,
  formatValue?: EntityValueFormatter,
  visibleColumns?: readonly string[] | null
): EntityCardColumn[] {
  const named = entityCardColumnPaths(presentation);
  const chosen =
    visibleColumns == null
      ? named.slice(0, MAX_SUMMARY_COLUMNS)
      : named.filter((path) => visibleColumns.includes(path));
  return chosen.map((path) => {
    // `resolveColumnValue`, NOT `resolveBinding`: a column may show an array of primitives
    // joined, and the strict binding coercion treats an array as absent. The seeded `person`
    // type names `aliases` — an array — as its third column, so with the strict read every
    // person card showed a permanent dash there.
    const raw = resolveColumnValue(entity, path);
    return {
      id: path,
      // The label comes from the LAST segment: a dotted path is `namespace.field`, and
      // "Sports game air date" is not a column heading. `resolveBinding` handles the dots.
      label: humanizeFieldName(path.includes('.') ? (path.split('.').pop() ?? path) : path),
      // A miss stays a miss: the formatter refines DISPLAY and must never be able to
      // invent a value or remove a slot.
      value:
        raw === null ? null : (formatValue?.(path, raw, columnFormat(presentation, path)) ?? raw),
    };
  });
}
