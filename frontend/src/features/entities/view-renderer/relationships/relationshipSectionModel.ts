/**
 * The relationship sections' pure model — everything about a Relationship Profile decidable
 * without a DOM, router or provider. `.ts`, not `.tsx`, so it spends none of the
 * `react-refresh/only-export-components` budget.
 *
 * Five things the contract does not carry:
 *
 * 1. `direction`. `relationshipProfile` has no such field and the route requires one —
 *    `section_relationships.py` validates `direction in ("incoming","outgoing")` with no
 *    default and no "both", so an omitted direction 400s exactly like a bogus one. A
 *    blanket `outgoing` renders the wrong half for the common shape: a Cast section on a
 *    Title needs `incoming`. {@link decideDirection} derives it, and reports whether the
 *    derivation has an answer yet.
 * 2. `sort.field` is free text but the route whitelists only `createdAt` and `title`, so
 *    {@link resolveSort} validates client-side and degrades rather than 400ing the section.
 * 3. There is no edge-field type or label contract: `RelationshipType` carries one semantic
 *    flag (`hierarchy`) and no properties block. Edge values are classified by SHAPE
 *    ({@link classifyEdgeValue}), so a string that looks like a date renders as one.
 * 4. `style.variant` is gone — it promised registry validation that had no registry, no
 *    rule and no reader.
 * 5. `previewSize` is read through `sectionSkeletons.ts`'s {@link previewSizeOf} and never
 *    re-derived: the skeleton height and the rendered row count must be the same number.
 *
 * `groupCounts.ts` consumes {@link resolveDirection} so a jump-chip badge counts the
 * direction the section will actually render. Date formatting is the renderer's job; this
 * module only says which values are dates.
 */

import { logger } from '@/utils/logger';
import type { RelationshipSectionRow, RelationshipTypeOption } from '../../api';
import type { Entity } from '../../types';
import {
  cardDescription,
  cueFields,
  MAX_SUMMARY_COLUMNS,
  type EntityCardArt,
  type EntityCardColumn,
  type EntityCardModel,
} from '../../model/entityCard';
import { readAnalysisStatus } from '../../model/analysisStatus';
import { edgeGuestSeconds, edgePartsToSeconds, edgeTimeToSeconds } from '@/shared/utils/edgeTime';
import { serializeRangeParts } from '@/shared/player/searchMatchBar';
import { entityMonogram } from '../headerBindings';
import type { EntityIdentity } from '../identity';
import { previewSizeOf } from '../sectionSkeletons';
import type { ViewRelationshipProfile, ViewSectionDefinition } from '../types';

/** The edge direction the section read requires. Never "both". */
export type EdgeDirection = 'incoming' | 'outgoing';

/** The renderers `relationship-list` can actually draw. */
export type RelationshipRenderer =
  | 'list'
  | 'cards'
  | 'chips'
  | 'tiles'
  | 'map-linked-cards'
  // A story's parts (`part-of-story`, incoming) in time order with a Play link.
  | 'parts'
  // A story's `possibly-same-story` proposals, both directions, with Open and Dismiss.
  | 'proposals';

/**
 * Rows a renderer previews before "View all ›".
 *
 * These MUST equal `SECTION_SKELETONS`' `defaultItemCount` for the same renderer
 * (list 8 / table 6 / cards 6) — pinned by
 * `__tests__/relationshipSectionModel.test.ts` against that table rather than
 * restated, so a change to one cannot silently diverge from the other.
 *
 * **`hierarchy-cards` deliberately has no entry.** It previews nothing: it renders
 * the WHOLE chain off `summary.ancestry`, which `context_summary.py` already bounds
 * server-side at `_MAX_ANCESTRY_DEPTH = 5` hops. A preview cap would be actively
 * wrong there — truncating a chain destroys its meaning, since "Episode → ? →
 * Series" is not a shorter version of the same fact — and the entry that used to
 * sit here had no production caller, so it existed only to be asserted. The
 * skeleton table keeps its own `defaultItemCount: 3` for the case the summary has
 * not landed yet, which is a HEIGHT estimate rather than a row cap.
 */
export const RELATIONSHIP_PREVIEW_DEFAULTS = {
  list: 8,
  table: 6,
  cards: 6,
  // Pills wrap several to a row, so a preview shows more of them than of cards: a
  // dozen topics is one glance, six would leave half the row's worth folded away.
  chips: 12,
  // Tiles are about twice as dense as cards, so a preview shows twice as many of them.
  tiles: 12,
  // The segment bar's preview is a count of LINKS (one segment each), tracks being fewer.
  segments: 8,
  'map-linked-cards': 6,
  // Both are rows: a parts row is taller (two description lines), a proposal is a list row.
  parts: 8,
  proposals: 8,
} as const;

/** Keys of {@link RELATIONSHIP_PREVIEW_DEFAULTS}. */
export type RelationshipPreviewKind = keyof typeof RELATIONSHIP_PREVIEW_DEFAULTS;

// One-shot logging

/**
 * Degradations already reported, so a re-render does not re-report them.
 *
 * A section re-renders on every query transition, so an un-deduped warning would
 * be a log flood for a condition that is a property of the DEFINITION and cannot
 * change between renders.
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
 * A TEST SEAM, and the same shape as `sectionTimeoutSignal`'s `timeoutMs`
 * override: "exactly one warning" is a claim about a run, and a module-level
 * dedupe set that outlives a test would make the second test asserting it see
 * zero. Production never calls this.
 */
export function resetRelationshipSectionWarnings(): void {
  reported.clear();
}

// Profile, renderer, preview size

/**
 * The section's Relationship Profile, or `null`.
 *
 * `null` for a section with no profile AND for one whose `relationshipType` is
 * blank: both are the same honest authoring gap, and neither can produce a legal
 * section read (`relationshipType` is required by the route).
 */
export function relationshipProfileOf(
  section: ViewSectionDefinition
): ViewRelationshipProfile | null {
  const profile = section.relationshipProfile;
  if (!profile) return null;
  return typeof profile.relationshipType === 'string' && profile.relationshipType.trim() !== ''
    ? profile
    : null;
}

/**
 * The effective renderer for a `relationship-list` section.
 *
 * Defaults to `'list'`. **An unsupported value degrades to `'list'` rather than
 * blanking**, because `renderer: 'timeline'` and `renderer: 'sequence-strip'` are
 * both legal on a `relationship-list` section per the schema, and `'table'` is
 * too — the timeline VISUAL is the `timeline` component and the strip is its own
 * registry key, so a list of the same rows is the honest degrade. Logged once,
 * never rendered as nothing.
 *
 * `'cards'` / `'map-linked-cards'` are the two that branch, and they are exactly
 * the two `sectionSkeletonSpec` branches on — so the reserved height and the
 * rendered shape agree by construction.
 */
export function rendererOf(section: ViewSectionDefinition): RelationshipRenderer {
  const renderer = section.relationshipProfile?.renderer;
  if (renderer === undefined || renderer === 'list') return 'list';
  if (
    renderer === 'cards' ||
    renderer === 'chips' ||
    renderer === 'tiles' ||
    renderer === 'map-linked-cards' ||
    renderer === 'parts' ||
    renderer === 'proposals'
  ) {
    return renderer;
  }
  reportOnce(
    `renderer:${section.id}:${renderer}`,
    '[EntityView] relationship renderer not implemented — rendering the list',
    { sectionId: section.id, renderer }
  );
  return 'list';
}

/**
 * The rows a section renders before "View all ›", and the number that fed its
 * skeleton height.
 *
 * Goes through `sectionSkeletons.ts`'s {@link previewSizeOf} — the ONE reader of
 * `relationshipProfile.previewSize` / `bindings.previewSize` — so the two cannot
 * disagree.
 */
export function relationshipPreviewSize(
  section: ViewSectionDefinition,
  kind: RelationshipPreviewKind
): number {
  return previewSizeOf(section, RELATIONSHIP_PREVIEW_DEFAULTS[kind]);
}

/** The preview kind for a `relationship-list` section's effective renderer. */
export function previewKindOfListRenderer(renderer: RelationshipRenderer): RelationshipPreviewKind {
  if (renderer === 'list') return 'list';
  if (renderer === 'chips') return 'chips';
  if (renderer === 'tiles') return 'tiles';
  if (renderer === 'parts') return 'parts';
  if (renderer === 'proposals') return 'proposals';
  return 'cards';
}

// Direction, derived not guessed

const EDGE_DIRECTIONS: readonly string[] = ['incoming', 'outgoing'];

function normalizeSlug(value: string | null | undefined): string {
  return (value ?? '').trim().toLowerCase();
}

function includesSlug(slugs: readonly string[] | undefined, slug: string): boolean {
  return (slugs ?? []).some((candidate) => normalizeSlug(candidate) === slug);
}

/** Inputs {@link decideDirection} derives from. All optional but `section`. */
export interface DirectionContext {
  section: ViewSectionDefinition;
  /** The PAGE entity's type slug (`summary.entityType` or `entity.entityTypeId`). */
  entityTypeId?: string | null;
  /** `useRelationshipTypes()` data, when the catalog has landed. */
  relationshipTypes?: readonly RelationshipTypeOption[];
  /**
   * Whether the catalog query has SETTLED — resolved or errored.
   *
   * The difference between "no answer yet" and "no answer, ever" is the whole
   * point of {@link DirectionDecision.decided}: with the catalog still in flight
   * the derivation is unanswered and the read must wait, but once the query has
   * errored (or come back without the type) nothing more is coming and `outgoing`
   * is the honest fallback. A caller that cannot wait — the jump-chip badge —
   * omits this and takes the fallback immediately, which is what it did before.
   */
  catalogSettled?: boolean;
}

/** A direction, plus whether the derivation actually has an answer yet. */
export interface DirectionDecision {
  /** The direction a read would carry. Meaningless while `decided` is false. */
  direction: EdgeDirection;
  /**
   * `true` once the direction may be committed to a request.
   *
   * `false` means only one thing: the catalog has not answered and no authored
   * override short-circuited it. A section must render its PENDING branch then —
   * not the designed empty state, whose "there is nothing here" is a claim about a
   * half nobody has picked yet.
   */
  decided: boolean;
}

/**
 * The direction the section read is issued with, and whether it can be issued yet.
 *
 * 1. `section.bindings.direction` when `'incoming'` or `'outgoing'` — the authored
 *    override, decided immediately since it needs no catalog.
 * 2. Derived from the relationship-type catalog against the page entity's type slug: in
 *    `sourceTypes` only → `outgoing`; in `targetTypes` only → `incoming`.
 * 3. Catalog still in flight → `decided: false`, no warning. Nothing is undecidable yet,
 *    and a section that fires the wrong half flashes an empty state that has rows in the
 *    other direction.
 * 4. Catalog settled and still not derivable → `outgoing`, decided, one warning. The type
 *    admits the page type on both endpoints or neither, has unconstrained (empty) endpoint
 *    lists, is absent from the catalog, or the catalog read failed.
 *
 * Residual: `relationshipProfile` carries no `direction`, so this is a `bindings`
 * convention plus a derivation plus a wait.
 */
export function decideDirection(context: DirectionContext): DirectionDecision {
  const { section, entityTypeId, relationshipTypes, catalogSettled } = context;

  const bound = section.bindings?.direction;
  if (typeof bound === 'string' && EDGE_DIRECTIONS.includes(bound)) {
    return { direction: bound as EdgeDirection, decided: true };
  }

  const relationshipType = relationshipProfileOf(section)?.relationshipType;
  const slug = normalizeSlug(entityTypeId);
  const typeId = normalizeSlug(relationshipType);
  const entry = relationshipTypes?.find((option) => normalizeSlug(option.id) === typeId);

  if (entry && slug !== '') {
    const isSource = includesSlug(entry.sourceTypes, slug);
    const isTarget = includesSlug(entry.targetTypes, slug);
    if (isSource && !isTarget) return { direction: 'outgoing', decided: true };
    if (isTarget && !isSource) return { direction: 'incoming', decided: true };
  }

  // UNANSWERED, not undecidable. The catalog is a 5-minute-cached page-independent
  // read that has simply not come back; warning here would fire on every cold page
  // open for a type that derives perfectly well one tick later, which is noise
  // about a non-event. The read waits instead.
  if (relationshipTypes === undefined && catalogSettled !== true) {
    return { direction: 'outgoing', decided: false };
  }

  // UNDECIDABLE. The catalog has said everything it is going to say and the answer
  // is still not in the data: both endpoints, neither, an unconstrained type, a
  // type missing from the catalog, or a failed catalog read. `outgoing` is the
  // fallback, said out loud exactly once.
  reportOnce(
    `direction:${section.id}:${typeId}:${slug}`,
    '[EntityView] relationship direction could not be derived — defaulting to outgoing',
    {
      sectionId: section.id,
      relationshipType: relationshipType ?? null,
      entityTypeId: slug === '' ? null : slug,
      catalogLoaded: relationshipTypes !== undefined,
      typeInCatalog: entry !== undefined,
    }
  );
  return { direction: 'outgoing', decided: true };
}

/**
 * Just the direction, for a caller that cannot wait for one.
 *
 * `groupCounts.ts` is that caller: a jump-chip badge is page chrome that has to
 * render a number as soon as the summary lands, and it takes the same `outgoing`
 * fallback the section would — so the two still agree at every point in time.
 */
export function resolveDirection(context: DirectionContext): EdgeDirection {
  return decideDirection(context).direction;
}

/**
 * The entity-type slugs that can sit on the OTHER end of this section's edges.
 *
 * `outgoing` reads the type's `targetTypes`, `incoming` its `sourceTypes` — the
 * counterpart is whichever endpoint the page entity is not. Empty means
 * unconstrained on the wire (any type), which is not a list worth naming, so it
 * comes back empty and the caller keeps its generic copy.
 *
 * Exists for the designed empty state: naming the kinds that WOULD appear here is
 * the empty-state voice ("Shoots, broadcasts and screenings will appear here when linked"),
 * and it is only cheap because the catalog is already a dependency of the direction.
 *
 * Two facts narrow the contract's raw endpoint list, so the copy never names a type
 * that could not appear here: the contract's endpoint PAIRS for the page's own type —
 * the raw list is the union across every pair, which on `depicts` made a production
 * set's empty "Stands in for" name characters, objects and wardrobe — and the section's
 * own `counterpartTypes` filter. The pair reading mirrors the server's
 * `validate_endpoint_pairs` (and the link dialog's `pairedEndpointTypes`).
 */
export function counterpartTypeSlugs(
  relationshipType: string | null | undefined,
  direction: EdgeDirection,
  relationshipTypes: readonly RelationshipTypeOption[] | undefined,
  scope: { pageTypeId?: string | null; declared?: readonly string[] | null } = {}
): string[] {
  const typeId = normalizeSlug(relationshipType);
  if (typeId === '') return [];
  const entry = relationshipTypes?.find((option) => normalizeSlug(option.id) === typeId);
  if (!entry) return [];
  const nonBlank = (slug: unknown): slug is string =>
    typeof slug === 'string' && slug.trim() !== '';
  let slugs = ((direction === 'incoming' ? entry.sourceTypes : entry.targetTypes) ?? []).filter(
    nonBlank
  );
  const pageTypeId = scope.pageTypeId?.trim();
  const pairs = entry.endpointPairs ?? [];
  if (pageTypeId && pairs.length > 0) {
    const paired = new Set(
      pairs.flatMap((pair) => {
        if (direction === 'incoming') return pair.target === pageTypeId ? [pair.source] : [];
        return pair.source === pageTypeId ? [pair.target] : [];
      })
    );
    slugs = slugs.length > 0 ? slugs.filter((slug) => paired.has(slug)) : [...paired];
  }
  const declared = (scope.declared ?? []).filter(nonBlank);
  if (declared.length > 0) {
    slugs = slugs.length > 0 ? slugs.filter((slug) => declared.includes(slug)) : declared;
  }
  return slugs;
}

/**
 * {@link counterpartTypeSlugs}, resolved to display labels.
 *
 * @param labelOf - the caller's slug→label resolver (`useEntityIdentityResolver`'s),
 *   injected the same way {@link edgeColumns} takes its humanizer, so this module
 *   stays free of the feature's component layer. A raw slug is never a label: the
 *   resolver humanizes an unknown one.
 * @param scope - the page's own type and the section's `counterpartTypes` filter (see
 *   {@link counterpartTypeSlugs}). A section that shows only some of the relationship's
 *   far-end types must not promise the others in its empty state.
 */
export function counterpartTypeLabels(
  relationshipType: string | null | undefined,
  direction: EdgeDirection,
  relationshipTypes: readonly RelationshipTypeOption[] | undefined,
  labelOf: (slug: string) => string,
  scope: { pageTypeId?: string | null; declared?: readonly string[] | null } = {}
): string[] {
  return counterpartTypeSlugs(relationshipType, direction, relationshipTypes, scope).map(labelOf);
}

// Sort, validated client-side

/** The route's sort whitelist. Anything else is a 400 that fails the section. */
export const SECTION_SORT_FIELDS = ['createdAt', 'title'] as const;

/** The `{sort, order}` a section read carries. Both absent = the route default. */
export interface ResolvedSort {
  sort?: (typeof SECTION_SORT_FIELDS)[number];
  order?: 'asc' | 'desc';
}

/**
 * Validate `profile.sort` against what the route accepts.
 *
 * `sort.field` is unconstrained in the schema but `parse_sort` whitelists exactly
 * `createdAt` and `title`, so a legal definition sorting a credit list by an edge
 * field would 400 and take its whole section down. A dropped field therefore omits
 * `sort` ENTIRELY — the route then defaults to `createdAt desc` — and logs once
 * naming the field.
 *
 * `order` is dropped with it on purpose: `sort.direction` is the author's intent
 * about THAT field, and silently applying it to `createdAt` instead would be a
 * fabricated ordering rather than a degrade.
 *
 * Note the naming collision the contract creates and this module keeps apart:
 * `sort.direction` is asc/desc and maps to the route's `order`, while
 * {@link EdgeDirection} is incoming/outgoing.
 */
export function resolveSort(profile: ViewRelationshipProfile | null, sectionId = ''): ResolvedSort {
  const sort = profile?.sort;
  if (!sort) return {};
  const field = typeof sort.field === 'string' ? sort.field.trim() : '';
  if (!SECTION_SORT_FIELDS.includes(field as (typeof SECTION_SORT_FIELDS)[number])) {
    reportOnce(
      `sort:${sectionId}:${field}`,
      '[EntityView] relationship sort field is not sortable server-side — using the default order',
      { sectionId, field, accepted: [...SECTION_SORT_FIELDS] }
    );
    return {};
  }
  const order = sort.direction === 'asc' || sort.direction === 'desc' ? sort.direction : undefined;
  return { sort: field as (typeof SECTION_SORT_FIELDS)[number], ...(order ? { order } : {}) };
}

// Edge-metadata columns, from value shapes

/** One edge-metadata column. `label` is the humanized authored key. */
export interface EdgeColumn {
  /** The `metadata` key, exactly as authored (`convert_case=False`). */
  field: string;
  /** Humanized header text. */
  label: string;
}

/** How one edge value renders. `absent` is the em-dash. */
export type EdgeValueKind = 'date' | 'date-range' | 'tag' | 'text' | 'absent';

/**
 * One classified edge value.
 *
 * `parts` carries the RAW strings — one for a date, two for a range, one for a tag
 * or text, none for `absent`. Formatting is the renderer's (`formatDate` needs the
 * i18n singleton, which has no business in a pure model).
 */
export interface EdgeCell {
  kind: EdgeValueKind;
  parts: readonly string[];
}

const ABSENT_CELL: EdgeCell = { kind: 'absent', parts: [] };

/** Anything longer than this is a sentence, and a pill around a sentence is not a tag. */
export const EDGE_TAG_MAX_LENGTH = 24;

/** Full ISO-8601 date or datetime (the shape `created_at` and edge dates use). */
const ISO_DATE =
  /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$/;

/** Every ISO date embedded anywhere in a string. */
const ISO_DATE_SCAN =
  /\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?/g;

/** A four-digit year. */
const YEAR_ONLY = /^\d{4}$/;

function isIsoDate(value: string): boolean {
  return ISO_DATE.test(value.trim());
}

/**
 * Whether a classified date part is a bare four-digit YEAR rather than a full date.
 *
 * The renderer needs this, and it is not cosmetic: `formatDate('2024')` parses the
 * year as midnight UTC and formats it locally, so `creditRange: "2024–2025"` rendered
 * as "Dec 31, 2023–Dec 31, 2024" in every negative-offset timezone — a day the
 * payload never stated, in the wrong year. A year is displayed as a year.
 */
export function isYearOnlyPart(value: string): boolean {
  return YEAR_ONLY.test(value.trim());
}

/**
 * Classify one edge value by SHAPE, because no type contract exists (see the
 * module doc, point 3).
 *
 * | Shape | Kind |
 * |---|---|
 * | ISO-8601 date/datetime string | `date` |
 * | array pair of ISO dates, or a string carrying two ISO dates | `date-range` |
 * | short string / boolean / number | `tag` |
 * | long string | `text` |
 * | object / other array / null / undefined / blank | `absent` |
 *
 * A relationship attribute is drawn as stored: no field name changes how it is drawn, and a
 * string of two years (`1999-2003`) is a short string like any other, not a range.
 *
 * The object case matters most: `[object Object]` in a credit table is the failure
 * this replaces, and an em-dash is the honest answer for a value this renderer
 * cannot show.
 */
export function classifyEdgeValue(value: unknown): EdgeCell {
  if (value === null || value === undefined) return ABSENT_CELL;

  if (Array.isArray(value)) {
    const pair = value.filter((entry): entry is string => typeof entry === 'string');
    if (value.length === 2 && pair.length === 2 && pair.every(isIsoDate)) {
      return { kind: 'date-range', parts: [pair[0].trim(), pair[1].trim()] };
    }
    // A list of tags, a nested array, a list of objects: none of them is a cell
    // this table can draw, and guessing would print `[object Object]`.
    return ABSENT_CELL;
  }

  if (typeof value === 'boolean' || typeof value === 'number') {
    return Number.isNaN(value as number) ? ABSENT_CELL : { kind: 'tag', parts: [String(value)] };
  }

  if (typeof value !== 'string') return ABSENT_CELL;

  const text = value.trim();
  if (text === '') return ABSENT_CELL;
  if (isIsoDate(text)) return { kind: 'date', parts: [text] };

  const scanned = text.match(ISO_DATE_SCAN);
  if (scanned && scanned.length === 2) {
    return { kind: 'date-range', parts: [scanned[0], scanned[1]] };
  }

  return text.length <= EDGE_TAG_MAX_LENGTH
    ? { kind: 'tag', parts: [text] }
    : { kind: 'text', parts: [text] };
}

/**
 * The edge-metadata columns a section renders, in AUTHORED order.
 *
 * From `profile.edgeFields` and **never** `Object.keys(row.metadata)`, which would
 * make the column set vary per row: a field named in `edgeFields` but absent from a
 * row renders an em-dash, so the author's columns are stable down the table.
 *
 * The rows are deliberately not a parameter. They cannot narrow the set (an absent
 * field still gets its column) and they cannot widen it (an unauthored key gets no
 * column), so taking them would imply an influence they do not have.
 *
 * @param humanize - the caller's field-name humanizer (`humanizeFieldName` from
 *   `components/entity-metadata-model.ts`), passed in so this stays free of the
 *   feature's component layer.
 */
export function edgeColumns(
  profile: ViewRelationshipProfile | null,
  humanize: (field: string) => string
): EdgeColumn[] {
  const fields = profile?.edgeFields;
  if (!Array.isArray(fields)) return [];
  const seen = new Set<string>();
  const columns: EdgeColumn[] = [];
  for (const field of fields) {
    if (typeof field !== 'string') continue;
    const key = field.trim();
    if (key === '' || seen.has(key)) continue;
    seen.add(key);
    columns.push({ field: key, label: humanize(key) });
  }
  return columns;
}

/**
 * The authored edge columns minus those no LOADED row fills, when `hideEmpty` is on.
 *
 * Judged on the rows in hand, so a column returns when a later page brings a value.
 * Authored order is kept. With no rows nothing is judged: the section is on its empty
 * state then and draws no table, and dropping every column would only make the
 * skeleton and the first page disagree.
 */
export function populatedEdgeColumns(
  columns: readonly EdgeColumn[],
  rows: readonly RelationshipSectionRow[],
  hideEmpty: boolean
): EdgeColumn[] {
  if (!hideEmpty || rows.length === 0) return [...columns];
  return columns.filter((column) =>
    rows.some((row) => edgeValueOf(row, column.field).kind !== 'absent')
  );
}

// Rows

/** Whether the counterpart is missing or soft-deleted — the link exception. */
export function isTombstone(row: RelationshipSectionRow): boolean {
  return row.counterpart.tombstone === true;
}

/**
 * The counterpart is in Trash: it has no live projection (so it is a tombstone to
 * the read plane) but its page still opens read-only, so the row keeps its link
 * and says "In trash".
 */
export function isInTrash(row: RelationshipSectionRow): boolean {
  return row.counterpart.status === 'trashed';
}

/** The counterpart's display title, never blank. */
export function counterpartTitle(row: RelationshipSectionRow, untitledLabel: string): string {
  return row.counterpart.title?.trim() || untitledLabel;
}

/**
 * The edge value for one column on one row.
 *
 * `metadata` is `Record<string, unknown>` passed through verbatim by the route
 * (`convert_case=False`), so keys are exactly as authored — no case juggling.
 */
export function edgeValueOf(row: RelationshipSectionRow, field: string): EdgeCell {
  return classifyEdgeValue(row.metadata?.[field]);
}

/** The edge type that ties a story to an hour it has parts in. */
export const STORY_EDGE_TYPE = 'contains-story';

/** The asset and range a participant card plays when the page itself is an interview. */
export interface CardAssetContext {
  assetId: string;
  kind: 'video' | 'audio';
  edge: NonNullable<Entity['primaryAssetEdge']>;
}

/**
 * The page interview's own asset and range, for its participant cards.
 *
 * A participant card used to play the PERSON's primary asset: for a person first seen on
 * another asset (a live hour, another programme) the card on this interview's page played
 * that other recording, at that other range. On an interview page the participant is shown
 * BECAUSE of this interview, so the card plays the interview's asset with the interview's
 * range marker (its `contains-interview` edge, the same edge the header cues to).
 *
 * Only for `has-participant` read outgoing from a page whose primary edge is a
 * `contains-interview` on a video or audio asset; `null` everywhere else, so every other
 * section keeps the counterpart's own art.
 */
export function interviewCardContext(
  relationshipType: string | null | undefined,
  direction: EdgeDirection,
  entity: Entity | undefined
): CardAssetContext | null {
  if (normalizeSlug(relationshipType) !== 'has-participant' || direction !== 'outgoing') {
    return null;
  }
  const edge = entity?.primaryAssetEdge;
  const kind = entity?.thumbnailAssetType;
  if (!edge || edge.relationshipType !== 'contains-interview' || !entity?.primaryAssetId) {
    return null;
  }
  if (kind !== 'video' && kind !== 'audio') return null;
  return { assetId: entity.primaryAssetId, kind, edge };
}

/**
 * One relationship row as the SAME card model the entities LIST renders.
 *
 * The list draws `PresentationCard` from an `EntityCardModel` (`entityCardModel`), and a
 * relationship section used to draw `CompactEntityCard` instead — so the same person
 * appeared as two different cards depending on which surface you were standing on. This
 * projection is what lets both surfaces render one component.
 *
 * It is built from the counterpart SNAPSHOT the section route returns, which is
 * deliberately less than a list row carries, so two model fields are filled differently
 * from the list's:
 *
 * - `columns` — on the list they are the type's Presentation Block resolved against the
 *   entity's `metadata`, and a counterpart snapshot has no metadata. What a section CAN
 *   show is the LINK: the `edgeFields` it authored (scope, period, credit), which the
 *   caller passes in as text already formatted (this module stays free of `formatDate`).
 *   None authored → no rows, rather than a dash per Presentation column the section never
 *   asked for.
 * - `verification` — an identity claim that only the entity payload carries.
 *
 * Art is typed exactly as the list types it: a counterpart whose thumbnail resolved from
 * its own primary VIDEO/AUDIO asset arms the pooled inline player over the poster, and it
 * carries the cue from the counterpart's OWN primary-asset edge — so the card shows the
 * frame at the moment that person appears rather than the top of the programme.
 *
 * Deliberately NOT this row's `metadata.startTime`: that says where the counterpart sits
 * inside the PAGE entity's asset, which is a different claim and the wrong cue for a card
 * that stands for the counterpart.
 */
export function counterpartCardModel(
  row: RelationshipSectionRow,
  identity: EntityIdentity,
  untitledLabel: string,
  columns: EntityCardColumn[] = [],
  context?: CardAssetContext | null
): EntityCardModel {
  const counterpart = row.counterpart;
  const title = counterpart.title?.trim() || untitledLabel;
  const thumbnail = counterpart.thumbnail ?? null;
  const kind = context ? context.kind : counterpart.thumbnailAssetType;
  const artAssetId = context ? context.assetId : counterpart.thumbnailAssetId;
  const edge = context ? context.edge : counterpart.primaryAssetEdge;
  const cueSeconds = edgeTimeToSeconds(edge?.startTime);
  const cueEnd = edgeTimeToSeconds(edge?.endTime);
  // A story counterpart's parts are on its own `contains-story` edge; an interview's parts
  // ride on every one of its edges, this row's included.
  const isStory = edge?.relationshipType === STORY_EDGE_TYPE;
  const cueParts = isStory
    ? edgePartsToSeconds(edge?.parts)
    : edgePartsToSeconds(
        context ? (context.edge.parts ?? row.metadata?.parts) : row.metadata?.parts
      );
  // An interview counterpart's card opens at its guest's first turn.
  const guest = isStory ? null : edgeGuestSeconds(edge, cueSeconds, cueEnd);
  const art: EntityCardArt =
    (kind === 'video' || kind === 'audio') && artAssetId
      ? {
          kind,
          assetId: artAssetId,
          ...cueFields(cueSeconds, cueEnd, cueParts, {
            guest,
            kind: isStory ? 'story' : undefined,
          }),
        }
      : { kind: 'image', assetId: null };
  return {
    id: counterpart.entityId,
    typeSlug: counterpart.entityTypeId ?? '',
    title,
    subtitle: counterpartSubtitle(counterpart),
    description: cardDescription(counterpart.description, title, counterpartSubtitle(counterpart)),
    thumbnail,
    art,
    monogram: entityMonogram(title, identity.label),
    columns: columns.slice(0, MAX_SUMMARY_COLUMNS),
    verification: null,
    analysisStatus: readAnalysisStatus(counterpart),
  };
}

/**
 * An ANCESTRY node as the same card model a relationship row produces.
 *
 * The chain comes off `summary.ancestry`, which is a smaller shape than a relationship row:
 * an id, a type and a label, and no thumbnail at all. So the card is honestly a monogram —
 * but it is the SAME card, sized by the same grid, as the participant two sections below it.
 * It used to be a different component entirely.
 */
export function ancestorCardModel(
  node: { entityId: string | null; entityTypeId: string | null; label: string },
  identity: EntityIdentity
): EntityCardModel {
  const title = node.label.trim();
  return {
    id: node.entityId ?? '',
    typeSlug: node.entityTypeId ?? '',
    title,
    subtitle: null,
    // The summary's chain carries no thumbnail, hence the monogram, always.
    thumbnail: null,
    art: { kind: 'image', assetId: null },
    monogram: entityMonogram(title, identity.label),
    columns: [],
    verification: null,
  };
}

// The overflow footer

/** "N of M · View all ›" state. `show: false` means render no footer at all. */
export interface OverflowFooter {
  show: boolean;
  /** Rows currently loaded — the N. */
  shown: number;
  /** The whole section's row count — the M, from `meta.summary.total`. */
  total: number;
}

/**
 * Whether "N of M · View all ›" renders, and with which numbers.
 *
 * The clause is `M > previewSize`, where M is the section query's own
 * `hits.total` — count = list by construction, which is why the footer can
 * be trusted against the header count. A section whose total fits in its preview
 * has nothing to expand to, so it renders no footer rather than a "6 of 6".
 */
export function overflowFooter(
  loadedCount: number,
  total: number,
  previewSize: number
): OverflowFooter {
  return { show: total > previewSize, shown: loadedCount, total };
}

// Hierarchy cards — `summary.ancestry`, no query at all

/** One rendered ancestor card. */
export interface HierarchyCard {
  key: string;
  entityId: string;
  /** Display text, never blank. */
  label: string;
  entityTypeId: string | null;
  /** True when the target row is missing or soft-deleted — so NOT a link. */
  isTombstone: boolean;
}

/** One `summary.ancestry` entry, structurally (avoids importing the whole type). */
interface AncestryLike {
  relationshipType: string;
  chain: ReadonlyArray<{
    entityId: string;
    title: string | null;
    entityTypeId: string | null;
    tombstone: boolean;
  }>;
}

/**
 * The ancestor cards for a `hierarchy-cards` section.
 *
 * Read off `summary.ancestry` — the SAME source as the header breadcrumb, so the
 * trail and the cards cannot disagree, and it costs zero requests. Selected by the
 * section's `relationshipType`, matching `sectionSkeletons`' `ancestryChainLength`
 * and `groupCounts`' hierarchy arm.
 *
 * **Ancestors only** — the chain walks UP, which is exactly what the design system's Episode
 * reference wants ("Season / Series cards"). The chain arrives nearest-parent-first
 * and is REVERSED to the breadcrumb's root-first reading order, so a reader who
 * has just read the trail sees the same sequence.
 *
 * `chain` carries no thumbnail, so a card's 44×58 slot is always the type-gradient
 * fallback. That is a fact about the payload, not a missing feature.
 */
export function hierarchyCards(
  ancestry: readonly AncestryLike[] | undefined,
  relationshipType: string | null,
  untitledLabel: string
): HierarchyCard[] {
  if (!relationshipType) return [];
  const entry = ancestry?.find((candidate) => candidate.relationshipType === relationshipType);
  if (!entry) return [];
  return [...entry.chain].reverse().map((node, index) => ({
    key: `${node.entityId}-${index}`,
    entityId: node.entityId,
    label: node.title?.trim() || untitledLabel,
    entityTypeId: node.entityTypeId,
    isTombstone: node.tombstone,
  }));
}

// Sequence strip — one type, both directions, no ordinal

/**
 * The strip needs NO ordinal, NO sibling lookup and NO contract change.
 *
 * The epics closure table asks for a "sequential prev/next contract", and the
 * model that satisfies it is: **a sequential relationship type whose OUTGOING edge
 * is `next` and whose INCOMING edge is `prev`.** Both are one hop from the page
 * entity, so the strip issues two reads on the same `relationshipType` — one per
 * direction — takes the first row of each, and renders prev · current · next.
 *
 * That is also why `direction` is absent from the profile for this component: the
 * strip needs both. And it matches the jump-chip count rule exactly
 * (`min(count, 2)` = "linked neighbour count (0–2)").
 *
 * An open question about edge direction needs no resolution here. What it assumes: the type
 * is authored so that source→target reads "comes before", i.e. the edge points
 * forward. A type authored backwards would render the strip mirrored, and nothing
 * in `RelationshipType` can currently say which way it points.
 */
export const SEQUENCE_STRIP_DIRECTIONS: Readonly<Record<'prev' | 'next', EdgeDirection>> = {
  prev: 'incoming',
  next: 'outgoing',
};

/** Where a counterpart interview's time link opens, or `null` when there is none. */
export interface CounterpartInterviewLink {
  assetId: string;
  startSeconds: number;
  endSeconds: number | null;
  search: { t: number; ts?: number; te?: number; parts?: string; gj?: number };
}

/**
 * The asset link for an interview counterpart: its programme hour (the counterpart's
 * primary asset) at the interview's start, with its end and parts. `null` unless the
 * counterpart is an interview whose primary edge is timed.
 */
export function counterpartInterviewLink(
  row: RelationshipSectionRow
): CounterpartInterviewLink | null {
  const counterpart = row.counterpart;
  const edge = counterpart.primaryAssetEdge;
  const assetId = counterpart.thumbnailAssetId;
  const isInterview =
    edge?.relationshipType === 'contains-interview' || counterpart.entityTypeId === 'interview';
  if (!isInterview || !assetId) return null;
  const startSeconds = edgeTimeToSeconds(edge?.startTime);
  if (startSeconds === null) return null;
  const rawEnd = edgeTimeToSeconds(edge?.endTime);
  const endSeconds = rawEnd !== null && rawEnd > startSeconds ? rawEnd : null;
  const parts =
    endSeconds === null
      ? undefined
      : serializeRangeParts(
          edgePartsToSeconds(row.metadata?.parts) ?? [{ startSeconds, endSeconds }]
        );
  // Opens at the guest's first turn when the edge knows it; the range keeps its lead-in.
  const guest = edgeGuestSeconds(edge, startSeconds, endSeconds);
  return {
    assetId,
    startSeconds,
    endSeconds,
    search: {
      t: guest ?? startSeconds,
      ...(guest === null ? {} : { ts: startSeconds, gj: guest }),
      ...(endSeconds === null ? {} : { te: endSeconds }),
      ...(parts === undefined ? {} : { parts }),
    },
  };
}

// Default headings

/** A story key entity's counterpart type → its heading key. */
const KEY_ENTITY_HEADINGS: Readonly<Record<string, string>> = {
  person: 'RELATIONSHIP_HEADINGS.PEOPLE',
  organization: 'RELATIONSHIP_HEADINGS.ORGANIZATIONS',
  topic: 'RELATIONSHIP_HEADINGS.TOPICS',
  location: 'RELATIONSHIP_HEADINGS.PLACES',
};

/**
 * The translation key of a `relationship-list` section's default heading, or `null` when
 * the section has its own label or no default applies (it then reads as it does today).
 *
 * The story relationship types ship sections without labels, so each page reads in the
 * reader's language: `part-of-story` is "Parts" on the story (counterparts interview /
 * monologue) and "Story" on a part (counterpart story); `has-key-entity` is named by its
 * counterpart type; `possibly-same-story` and `contains-story` have one heading each.
 */
export function defaultRelationshipHeadingKey(section: ViewSectionDefinition): string | null {
  if (section.label) return null;
  if (section.component !== 'relationship-list') return null;
  const profile = relationshipProfileOf(section);
  if (!profile) return null;
  const counterparts = (profile.counterpartTypes ?? []).map((slug) => normalizeSlug(slug));
  switch (normalizeSlug(profile.relationshipType)) {
    case 'part-of-story':
      return counterparts.includes('story')
        ? 'RELATIONSHIP_HEADINGS.STORY'
        : 'RELATIONSHIP_HEADINGS.PARTS';
    case 'has-key-entity': {
      const keys = new Set(counterparts.map((slug) => KEY_ENTITY_HEADINGS[slug]));
      // One heading only when every counterpart type maps to the same one.
      if (keys.size !== 1) return null;
      const [key] = keys;
      return key ?? null;
    }
    case 'possibly-same-story':
      return 'RELATIONSHIP_HEADINGS.POSSIBLY_SAME';
    case STORY_EDGE_TYPE:
      return 'RELATIONSHIP_HEADINGS.STORIES';
    default:
      return null;
  }
}

/**
 * A section's heading text: its own label, else its default heading (see
 * {@link defaultRelationshipHeadingKey}), else `untitled`. Each key is a literal `t(` call
 * so the i18n key check sees it.
 */
export function relationshipSectionHeading(
  section: ViewSectionDefinition,
  t: (key: string) => string,
  untitled: string
): string {
  if (section.label) return section.label;
  switch (defaultRelationshipHeadingKey(section)) {
    case 'RELATIONSHIP_HEADINGS.STORY':
      return t('RELATIONSHIP_HEADINGS.STORY');
    case 'RELATIONSHIP_HEADINGS.PARTS':
      return t('RELATIONSHIP_HEADINGS.PARTS');
    case 'RELATIONSHIP_HEADINGS.PEOPLE':
      return t('RELATIONSHIP_HEADINGS.PEOPLE');
    case 'RELATIONSHIP_HEADINGS.ORGANIZATIONS':
      return t('RELATIONSHIP_HEADINGS.ORGANIZATIONS');
    case 'RELATIONSHIP_HEADINGS.TOPICS':
      return t('RELATIONSHIP_HEADINGS.TOPICS');
    case 'RELATIONSHIP_HEADINGS.PLACES':
      return t('RELATIONSHIP_HEADINGS.PLACES');
    case 'RELATIONSHIP_HEADINGS.POSSIBLY_SAME':
      return t('RELATIONSHIP_HEADINGS.POSSIBLY_SAME');
    case 'RELATIONSHIP_HEADINGS.STORIES':
      return t('RELATIONSHIP_HEADINGS.STORIES');
    default:
      return untitled;
  }
}

/**
 * A counterpart's subtitle, unless it only restates the analysis status.
 *
 * The server resolves `subtitle` from the counterpart type's subtitle field. For a story
 * that field is `analysisStatus`, so the row arrived with the subtitle `final` beside the
 * "Final" status badge every row and card already draws: the same fact twice, the second
 * time as a raw value. The subtitle is a resolved string with no field name attached, so
 * the comparison is by value against the status the badge reads. Any other subtitle,
 * including one on a counterpart with no status, is returned unchanged.
 */
export function counterpartSubtitle(
  counterpart: Pick<RelationshipSectionRow['counterpart'], 'subtitle'> &
    Parameters<typeof readAnalysisStatus>[0]
): string | null {
  const subtitle = counterpart?.subtitle ?? null;
  if (!subtitle) return null;
  const status = readAnalysisStatus(counterpart)?.status;
  return status && subtitle.trim().toLowerCase() === status ? null : subtitle;
}

/**
 * Whether this section's rows may be unlinked from this page.
 *
 * Three conditions, all necessary: the server's `link` capability from the context
 * summary (fail-closed, the gate an empty section's link button uses); an OUTGOING
 * section, because the delete route is addressed through the SOURCE entity and on an
 * incoming row that is the counterpart; and not a two-hop (`via`) section, whose rows are
 * another entity's links.
 */
export function canUnlinkRows(
  summary: { actions?: Record<string, boolean> } | undefined,
  direction: string | undefined,
  isTwoHop: boolean
): boolean {
  return summary?.actions?.link === true && direction === 'outgoing' && !isTwoHop;
}

/** Who made a link, as the "Linked" cell reads it. */
export type LinkedByLabel =
  | { kind: 'pipeline'; name: string; executionId: string }
  | { kind: 'agent'; name: string }
  /** `name`: resolved; `''`: a removed account; `undefined`: the directory cannot say. */
  | { kind: 'person'; name: string | undefined }
  | { kind: 'system' }
  | { kind: 'unknown' };

const PERSON_ACTOR_TYPES: readonly string[] = ['user', 'api_key'];

/** Whether naming this row's writer needs the people directory. */
export function linkedByNeedsDirectory(row: Pick<RelationshipSectionRow, 'linkedBy'>): boolean {
  const type = row.linkedBy?.type;
  // No named writer at all: the id may still be a person's, which only the directory knows.
  if (!type) return true;
  // A person the server already named needs no directory read.
  return PERSON_ACTOR_TYPES.includes(type) && !row.linkedBy?.name?.trim();
}

/**
 * Who made the link. NEVER the raw id.
 *
 * `createdBy` is a bare actor id, and the cell used to print it: a pipeline-made link
 * read `09f0a099-345c-…`. The row's `linkedBy` says what the id names, so the cell can
 * say "Pipeline Live interviews", a person's name, or "Media Lake".
 *
 * A row with no `linkedBy` (the read plane could not say) is a person only if the
 * directory knows the id. Anything else is `unknown`: an id that is not a known person
 * is most likely a pipeline's, and printing it would name nothing to a reader.
 */
export function linkedByLabel(
  row: Pick<RelationshipSectionRow, 'linkedBy' | 'createdBy'>,
  resolvePerson: (id: string) => string | undefined
): LinkedByLabel {
  const actor = row.linkedBy;
  if (!actor?.type) {
    const id = row.createdBy?.trim();
    const known = id ? resolvePerson(id) : undefined;
    return known ? { kind: 'person', name: known } : { kind: 'unknown' };
  }
  if (actor.type === 'pipeline') {
    return { kind: 'pipeline', name: actor.name.trim(), executionId: actor.executionId.trim() };
  }
  if (actor.type === 'agent') return { kind: 'agent', name: actor.name.trim() };
  if (PERSON_ACTOR_TYPES.includes(actor.type)) {
    // The server names the person on its own identity, so a reader who may not list the
    // tenant's users still sees who it was. The directory is the fallback for a row
    // served before that, and only an administrator's page can read it.
    const named = actor.name.trim();
    return { kind: 'person', name: named || (actor.id ? resolvePerson(actor.id) : undefined) };
  }
  return { kind: 'system' };
}
