/**
 * The asset sections' pure model — everything decidable without a DOM, router or provider.
 * `.ts`, not `.tsx`, so it spends none of the `react-refresh/only-export-components` budget.
 *
 * Seven things neither the contract nor the wire can tell a caller:
 *
 * 1. The chip vocabulary does not partition the total. `assetType` is the backend
 *    `MediaType` enum (nine members) and the chips name four, so `all` is
 *    `summary.counts.assets.total` and never a sum of visible chips. An `other` chip is
 *    worse than incomplete: its count is derivable, its filter is not.
 * 2. An unrecognised `assetType` never 400s — `section_assets.py` is
 *    `params.get("assetType") or None` with no validation, so a typo returns `items: []`
 *    and is indistinguishable from an empty bucket. Every chip's wire value comes from
 *    {@link ASSET_TYPE_CHIPS}.
 * 3. `previewSize` can only travel in the open `bindings` object — `section` is
 *    `additionalProperties: false` with no asset profile. `parse_page_size` 400s above 100
 *    rather than clamping (`section_common.py`), so {@link assetPreviewSize} caps instead of
 *    letting a legal definition kill its own section.
 * 4. A saved filter can be schema-legal and still wrong three ways — see
 *    {@link savedFilterChips}, which refuses all three with a warning naming the chip.
 * 5. The item's own `assetType` is a PARAM, not a predicate: merged into `predicates` it
 *    terms on `predicates.assetType`, which the alias map never produces, and matches
 *    nothing. {@link activeFilterParams} is the only place that split is made.
 * 6. A never-resolved tombstone carries the EMPTY STRING, not `null` (`read_plane.py`
 *    returns `{title: "", asset_type: "", tombstone: true}`), so {@link assetTitle} is
 *    `?.trim() || fallback`.
 * 7. There is no asset-type → glyph map in the repo; the near-misses are renderer
 *    components or unexported local switches. {@link assetTypeGlyphKey} normalises through
 *    the exported `ASSET_TYPE_MAP` rather than adding a second vocabulary.
 *
 * {@link overflowFooter} is imported from the relationship model rather than re-derived.
 */

import {
  Box,
  File,
  FileArchive,
  FileAudio,
  FileCode,
  FileImage,
  FileText,
  FileVideo,
  type LucideIcon,
} from 'lucide-react';
import { logger } from '@/utils/logger';
import {
  edgeGuestSeconds,
  edgePartsToSeconds,
  edgeTimeToSeconds,
  type EdgePartSeconds,
} from '@/shared/utils/edgeTime';
import { serializeRangeParts } from '@/shared/player/searchMatchBar';
import { ASSET_TYPE_MAP } from '@/features/assets/utils/transformAsset';
import type { AspectRatio, AssetCardData } from '@/shared/components/cards/types';
import type { AssetSectionParams, AssetSectionRow, ContextSummary } from '../../api';
import { overflowFooter } from '../relationships/relationshipSectionModel';
import { MAX_PAGE_SIZE, previewSizeOf } from '../sectionSkeletons';
import type { ViewSavedFilter, ViewSectionDefinition, ViewSectionStyle } from '../types';

export { overflowFooter };
export type { OverflowFooter } from '../relationships/relationshipSectionModel';

/** Which asset component a section is. Drives every per-kind default. */
export type AssetSectionKind = 'gallery' | 'table';

// One-shot logging

/**
 * Degradations already reported, so a re-render does not re-report them.
 *
 * Every condition reported through here is a property of the DEFINITION, so it cannot
 * change between renders — and a section re-renders on every query transition, which
 * would otherwise make one authoring mistake a log flood.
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
 * A TEST SEAM, the same shape as `resetRelationshipSectionWarnings`: "exactly one
 * warning" is a claim about a run, and a module-level set that outlived a test would
 * make the second test asserting it see zero. Production never calls this.
 */
export function resetAssetSectionWarnings(): void {
  reported.clear();
}

// The fixed type-filter chip row

/**
 * THE chip row (`all/video/audio/image/document`), and the only place a chip's
 * wire value is written.
 *
 * Every label, count, request param and glyph keys off this tuple, so correction 2's
 * typo class — an unrecognised `assetType` that returns a silent, indistinguishable
 * `items: []` — cannot exist by construction.
 *
 * `assetType: null` on `all` is not "no chip": it is "no `assetType` param", which is
 * a materially different request from `assetType=` (see {@link activeFilterParams}).
 */
export const ASSET_TYPE_CHIPS = [
  { key: 'all', assetType: null },
  { key: 'video', assetType: 'video' },
  { key: 'audio', assetType: 'audio' },
  { key: 'image', assetType: 'image' },
  { key: 'document', assetType: 'document' },
] as const;

/** One of the five fixed chips. */
export type AssetTypeChip = (typeof ASSET_TYPE_CHIPS)[number]['key'];

/**
 * The CLOSED wire vocabulary for `assetType` — the backend `MediaType` enum, all TEN
 * members (`backend/src/assets/domain/models.py`; `caption` was renamed `timed_text`
 * and `data` added by the media-type migration), plus the legacy `caption` spelling
 * that pre-migration writers and search documents still carry.
 *
 * Named explicitly rather than derived from `ASSET_TYPE_MAP`: this is the set of
 * values legal ON THE WIRE, while the map is the rendering translation — the two
 * agree today, but a wire value must stay accepted here even if its rendering
 * translation changes. This is the set `savedFilterChips` validates an authored
 * `assetType` against, which is possible for exactly one reason: unlike a
 * predicate FIELD (residual 5 — the `ASSETPRED#v1` row is exposed by no API), the type
 * vocabulary is closed and knowable client-side.
 *
 * **Coupled to the backend enum.** An eleventh `MediaType` member has to be added here
 * too, or a legal saved filter naming it is refused. That is the trade for closing the
 * silent-empty class: an unrecognised `assetType` is not a 400, it is a 200 with
 * `items: []` (`section_assets.py:68` — `params.get("assetType") or None`, term-matched
 * with zero validation), so an authoring typo is otherwise indistinguishable from a real
 * empty bucket. Recorded as a residual.
 */
export const ASSET_WIRE_TYPES: readonly string[] = [
  'video',
  'audio',
  'image',
  'timed_text',
  'document',
  'project',
  'model',
  'data',
  'archive',
  'other',
  // Legacy pre-migration spelling of `timed_text` (S3 connector <= 3.0.1 and
  // pre-rename search documents still carry it) — accepted, never authored.
  'caption',
];

/** The wire `assetType` for a chip — `null` for `all`. */
export function chipAssetType(chip: AssetTypeChip): string | null {
  return ASSET_TYPE_CHIPS.find((entry) => entry.key === chip)?.assetType ?? null;
}

/**
 * The count a fixed chip renders — SUMMARY-borne, so zero fetches.
 *
 * `counts.assets = {total, byType: [{assetType, count}]}` is already on the context
 * summary (`context_summary.py:176-183`) and already consumed by `groupCounts.ts`, so
 * "caller-visible counts" needs no request at all and `groupCounts`' no-fetch-for-a-
 * count rule is satisfied by construction.
 *
 * - `all` → `counts.assets.total`. **Never a sum of the four visible chips**: the wire
 *   vocabulary has nine members, so a sum is strictly smaller the moment a
 *   caption/project/model/archive/other asset exists — and a never-resolved tombstone
 *   carries `asset_type: ""`, which matches no named chip and appears only under `all`.
 * - a named type → its `byType` row's count, or **`0`** when there is no row. An
 *   honest zero, the same rule `groupCounts`' pinned-assetType arm already uses: the
 *   aggregation reports every bucket it has, so a missing bucket IS zero.
 * - `null` only while the summary has not landed — countless, renders nothing.
 */
export function assetChipCount(
  chip: AssetTypeChip,
  summary: ContextSummary | undefined
): number | null {
  const counts = summary?.counts?.assets;
  if (!counts) return null;
  const wireType = chipAssetType(chip);
  if (wireType === null) return Number.isFinite(counts.total) ? counts.total : 0;
  const row = (counts.byType ?? []).find((entry) => entry.assetType === wireType);
  return row && Number.isFinite(row.count) ? row.count : 0;
}

// PreviewSize, pageSize, and the two caps

/**
 * The route's `pageSize` ceiling (`section_common.py` `MAX_PAGE_SIZE`) — re-exported.
 *
 * It moved to `sectionSkeletons.ts` because `previewSizeOf`
 * now clamps to it: `parse_page_size` **raises a 400 above it and never clamps**, so an
 * authored `previewSize: 500` was both a dead section (the relationship half applies no
 * cap of its own) and a placeholder reserved for 500 items' worth of grid. Bounding the
 * ONE reader of `previewSize` fixes the request and the reserved height together, and it
 * moves no legal definition. Re-exported here so the asset half's two bounds still read
 * side by side.
 */
export { MAX_PAGE_SIZE };

/** The route's `pageSize` default (`section_common.py` `DEFAULT_PAGE_SIZE`). */
export const ASSET_PAGE_SIZE = 25;

/**
 * Rows/tiles a section previews before "View all ›", per component.
 *
 * These MUST equal `SECTION_SKELETONS`' `defaultItemCount` for the same component
 * (gallery 4 / table 6 — exactly the AC's numbers), and
 * `__tests__/assetSectionModel.test.ts` pins them AGAINST that table rather than
 * restating the literals, the way `RELATIONSHIP_PREVIEW_DEFAULTS` is pinned. The
 * reserved skeleton height and the rendered tile count have to be the same number or
 * a lazy arrival reflows the page.
 */
export const ASSET_PREVIEW_DEFAULTS: Readonly<Record<AssetSectionKind, number>> = {
  gallery: 4,
  table: 6,
};

/** A positive integer, or `null` — guards an undeclared `bindings` value. */
function positiveInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null;
}

/**
 * The section's expanded page size — what "View all ›" re-reads at.
 *
 * `bindings.pageSize` is an UNDECLARED field surviving only because `bindings` has no
 * `additionalProperties: false` ("Permissive at the structural stage", schema lines
 * 179-182), so it is read through the same `positiveInt` discipline `previewSizeOf`
 * uses. Capped at {@link MAX_PAGE_SIZE} because the route 400s above it.
 */
export function assetPageSize(section: ViewSectionDefinition): number {
  const authored = positiveInt(section.bindings?.pageSize) ?? ASSET_PAGE_SIZE;
  return Math.min(authored, MAX_PAGE_SIZE);
}

/**
 * The tiles/rows a section previews, with both caps applied.
 *
 * `min(authored, pageSize, MAX_PAGE_SIZE)`:
 *
 * - the `pageSize` term is the AC's "capped at `pageSize`" (also the contract's own
 *   semantic rule, `previewSize ≤ pageSize`);
 * - the {@link MAX_PAGE_SIZE} term is what stops an authored `previewSize: 500` from
 *   becoming a 400 on page open, because the preview size IS the request's `pageSize`.
 *
 * **Logged once when either cap actually bites**, naming the authored value and the
 * applied one. A silently-reduced preview is a surprise, and this is the only signal
 * an author gets that the section is not showing what they asked for.
 *
 * The authored value comes from `sectionSkeletons.previewSizeOf` — the ONE reader of
 * `relationshipProfile.previewSize` / `bindings.previewSize` — so the skeleton and
 * the render read the same source.
 */
export function assetPreviewSize(section: ViewSectionDefinition, kind: AssetSectionKind): number {
  const authored = previewSizeOf(section, ASSET_PREVIEW_DEFAULTS[kind]);
  const pageSize = assetPageSize(section);
  const applied = Math.min(authored, pageSize, MAX_PAGE_SIZE);
  if (applied < authored) {
    reportOnce(
      `previewSize:${section.id}:${authored}`,
      '[EntityView] asset previewSize capped — the section shows fewer than the definition asked for',
      {
        sectionId: section.id,
        authored,
        applied,
        // Which bound bit. Both can, and then the smaller one is the reason.
        cappedByPageSize: pageSize < authored,
        cappedByMaxPageSize: MAX_PAGE_SIZE < authored,
        pageSize,
        maxPageSize: MAX_PAGE_SIZE,
      }
    );
  }
  return applied;
}

/** Which asset component this section is. */
export function assetKindOf(section: ViewSectionDefinition): AssetSectionKind {
  return section.component === 'asset-table' ? 'table' : 'gallery';
}

/**
 * The chip a section OPENS on, from `bindings.assetType`.
 *
 * **`bindings.assetType` is a DEFAULT, not a pin — the section's opening chip and nothing
 * more.** It cannot be a hard scope: the spec requires all five fixed chips to render, so the
 * reader always has an escape and the filtered-empty state's own clear-filter affordance is
 * one. `groupCounts.sectionPrimaryCount` used to read the same field as a pin for the
 * jump-chip badge, which meant that after one click the badge counted one type while the
 * section showed everything, permanently; its asset arm now counts
 * `counts.assets.total` — what the section can REACH, which is definition-invariant and
 * therefore cannot go stale when the reader moves.
 *
 * Opening on the field stays: the first paint agrees with the page chrome (a pinned `video`
 * section's `total` badge and its own `video` count line describe different things, but
 * neither is wrong and neither changes underneath the reader), and it is the only way an
 * author can say "start here".
 *
 * A pinned type outside the four named chips (`timed_text`, `project`, `model`,
 * `data`, `archive`, `other`, legacy `caption`) is not expressible in the chip row,
 * so the section opens on `all` and says so once.
 */
export function initialAssetTypeChip(section: ViewSectionDefinition): AssetTypeChip {
  const pinned = section.bindings?.assetType;
  if (typeof pinned !== 'string' || pinned.trim() === '') return 'all';
  const wireType = pinned.trim();
  const chip = ASSET_TYPE_CHIPS.find((entry) => entry.assetType === wireType);
  if (chip) return chip.key;
  reportOnce(
    `pinnedAssetType:${section.id}:${wireType}`,
    '[EntityView] bindings.assetType names a type with no fixed chip — opening on all',
    {
      sectionId: section.id,
      assetType: wireType,
      chips: ASSET_TYPE_CHIPS.map((entry) => entry.assetType).filter((value) => value !== null),
    }
  );
  return 'all';
}

// Saved-filter chips, with the five translation gaps closed

/** A predicate value the route will accept: a FINITE JSON scalar. */
export type PredicateScalar = string | number | boolean;

/** One renderable saved-filter chip. */
export interface AssetSavedFilterChip {
  /** The AUTHORED index — the chip's identity in section state (labels may repeat). */
  index: number;
  label: string;
  /** Goes to the `assetType` PARAM. Never merged into {@link predicates}. */
  assetType: string | null;
  /** A SINGLE-key object — the contract's item shape is singular. */
  predicates: Record<string, PredicateScalar>;
}

/** Why a saved filter was refused. */
export type SavedFilterRefusal =
  'missing-value' | 'non-scalar-value' | 'blank' | 'unknown-asset-type';

/** One refused saved filter, kept so a caller can report what the author lost. */
export interface DroppedSavedFilter {
  index: number;
  label: string;
  field: string;
  reason: SavedFilterRefusal;
}

/** {@link savedFilterChips}' result. */
export interface SavedFilterChips {
  chips: AssetSavedFilterChip[];
  dropped: DroppedSavedFilter[];
}

/**
 * Whether a predicate value survives the round trip to `parse_predicates`.
 *
 * Scalars only, and **finite** ones: `_SCALAR_TYPES` is `(str, int, float, bool)`,
 * but `JSON.stringify({a: NaN})` emits `{"a":null}`, which is not a scalar on the
 * Python side and is a 400 — so a non-finite number is refused here rather than
 * turned into one.
 */
function isPredicateScalar(value: unknown): value is PredicateScalar {
  if (typeof value === 'string' || typeof value === 'boolean') return true;
  return typeof value === 'number' && Number.isFinite(value);
}

/**
 * The renderable saved-filter chips, in AUTHORED order, plus the refused ones.
 *
 * A chip is **REFUSED** when any of three things is true, and the refusal lives here
 * rather than in a component so there is one place to read the rules:
 *
 * 1. **`predicate.value` is absent.** `value` is OPTIONAL in the schema, and
 *    `JSON.stringify({[field]: undefined})` is `"{}"` — which
 *    `section_common.py:145` (`return decoded or None`) maps to **no filter**. So the
 *    chip would render the UNFILTERED list while presenting itself as filtered:
 *    nothing 400s, nothing is empty, the numbers are just wrong. The worst failure
 *    mode in this story, and an authoring error rather than a degrade.
 * 2. **`predicate.value` is not a finite scalar** (array / object / `null` / NaN).
 *    Schema-legal ("any JSON type") and a **400** at `parse_predicates`, which would
 *    take the whole section down — the same rule as the relationship sort validation:
 *    never let a legal definition kill its own section.
 * 3. **`label` or `predicate.field` is blank after trimming.** Unrenderable and
 *    unqueryable respectively.
 * 4. **The item's own `assetType` is not in {@link ASSET_WIRE_TYPES}.** The fixed chips
 *    close correction 2's typo class BY CONSTRUCTION — every value comes from
 *    {@link ASSET_TYPE_CHIPS} — and the authored path left it wide open: `assetType:
 *    'Image'` is schema-legal, survives the three shape refusals, term-matches nothing on
 *    `asset_display.asset_type`, and produces the filtered-empty state naming the author's
 *    own label with no error anywhere. Checkable here for one reason and only one: the wire
 *    vocabulary is a CLOSED nine-member enum, unlike a predicate field.
 *
 * For the chips that survive:
 *
 * - `predicates` is a **single-key** object. A chip cannot express a conjunction,
 *   because the contract's item carries exactly one `predicate`.
 * - the item's own `assetType` goes to the **`assetType` param** (see
 *   {@link activeFilterParams}), never into `predicates`.
 * - **field names are unverifiable client-side.** The queryable set is the
 *   `ASSETPRED#v1` row, exposed by no API, so a wrong field is zero rows with no
 *   error. The schema defers it to the semantic validator ("Predicate fields must be
 *   projected + queryable (semantic rule)").
 */
export function savedFilterChips(section: ViewSectionDefinition): SavedFilterChips {
  const authored = section.savedFilters;
  if (!Array.isArray(authored)) return { chips: [], dropped: [] };

  const chips: AssetSavedFilterChip[] = [];
  const dropped: DroppedSavedFilter[] = [];

  authored.forEach((filter: ViewSavedFilter, index) => {
    const label = typeof filter?.label === 'string' ? filter.label.trim() : '';
    const field = typeof filter?.predicate?.field === 'string' ? filter.predicate.field.trim() : '';
    const refuse = (reason: SavedFilterRefusal, extra?: Record<string, unknown>) => {
      dropped.push({ index, label, field, reason });
      reportOnce(
        `savedFilter:${section.id}:${index}:${reason}`,
        '[EntityView] saved-filter chip refused — it cannot produce the list it claims',
        { sectionId: section.id, index, label, field, reason, ...(extra ?? {}) }
      );
    };

    if (label === '' || field === '') {
      refuse('blank');
      return;
    }
    if (!Object.prototype.hasOwnProperty.call(filter.predicate, 'value')) {
      refuse('missing-value');
      return;
    }
    const value = filter.predicate.value;
    if (value === undefined) {
      refuse('missing-value');
      return;
    }
    if (!isPredicateScalar(value)) {
      refuse('non-scalar-value');
      return;
    }

    const assetType = typeof filter.assetType === 'string' ? filter.assetType.trim() : '';
    // Refusal 4. An `assetType` outside the closed wire enum matches nothing and returns
    // 200 + `items: []`, so the chip would present a silent wrong list under the author's
    // own label. Refused whole rather than stripped: a chip that quietly filtered by its
    // predicate alone would be a DIFFERENT list from the one authored, which is the same
    // class of lie one step quieter.
    if (assetType !== '' && !ASSET_WIRE_TYPES.includes(assetType)) {
      refuse('unknown-asset-type', { assetType, knownAssetTypes: ASSET_WIRE_TYPES });
      return;
    }
    chips.push({
      index,
      label,
      assetType: assetType === '' ? null : assetType,
      predicates: { [field]: value },
    });
  });

  return { chips, dropped };
}

// The active filter → request params

/**
 * The section's active filter. **Single-active across BOTH chip rows.**
 *
 * Not an arbitrary simplification — it is what the CONTRACT models: a `savedFilters`
 * item carries its own optional `assetType`, i.e. the author expresses "Photos that
 * are approved" as ONE chip rather than as an intersection the reader assembles.
 * Multi-select would also produce states whose count nothing can produce (there is no
 * per-predicate aggregation anywhere).
 */
export interface ActiveAssetFilter {
  type: AssetTypeChip;
  savedFilter: AssetSavedFilterChip | null;
}

/**
 * The ONE place a chip becomes request params.
 *
 * A saved filter wins outright (selecting one resets the type row to `all`), and its
 * own `assetType` rides the **`assetType` param**. Merged into `predicates` it would
 * become `{"term": {"predicates.assetType": …}}`, and the projection's alias map is
 * `type` → `asset_type` — never `assetType` — so the merged form matches nothing and
 * returns a silent empty list. A one-character-looking mistake with no error.
 *
 * `all` with no saved filter emits **neither key**, so the request carries no
 * `assetType` at all rather than an empty one.
 */
export function activeFilterParams(
  active: ActiveAssetFilter
): Pick<AssetSectionParams, 'assetType' | 'predicates'> {
  if (active.savedFilter) {
    const { assetType, predicates } = active.savedFilter;
    return { ...(assetType ? { assetType } : {}), predicates };
  }
  const wireType = chipAssetType(active.type);
  return wireType === null ? {} : { assetType: wireType };
}

/** Whether the active filter is anything other than `all` + no saved filter. */
export function isFilteredActive(active: ActiveAssetFilter): boolean {
  return active.savedFilter !== null || active.type !== 'all';
}

/**
 * Whether the entity has NO assets at all — summary-borne, so it costs nothing.
 *
 * This is the term that decides WHICH empty state a filtered section draws, and it exists
 * because `bindings.assetType` is a DEFAULT: a pinned section is `isFiltered` from its
 * first paint, so keying the two empties on `isFiltered` alone made the designed
 * state unreachable for every pinned section AND rendered "This entity has assets, but
 * none match Video" against an entity whose `counts.assets.total` is 0. That sentence is
 * simply false, and it is the failure the AC's "empty filters render honestly" clause
 * names — the reader could not tell "no videos here" from "nothing here", because the
 * section only ever said the first.
 *
 * `false` while the summary is still in flight (countless is not zero), which is correct:
 * an unknown population may not be asserted either way, and the filtered copy no longer
 * asserts one.
 */
export function entityHasNoAssets(summary: ContextSummary | undefined): boolean {
  return assetChipCount('all', summary) === 0;
}

// Rows

/**
 * Whether the linked asset is missing or soft-deleted — the not-a-link exception.
 *
 * The flag is at `row.display.tombstone`, **not** `counterpart.tombstone`, so Story
 * 1.13's `isTombstone` cannot be reused on an asset row: it would read `undefined`
 * off a shape that does not have that key and report every tombstone as live.
 */
export function isAssetTombstone(row: AssetSectionRow): boolean {
  return row.display?.tombstone === true;
}

/**
 * The asset's display title, never blank.
 *
 * `?.trim() || fallback`, not `??`: a never-resolved tombstone's title is the empty
 * STRING (`read_plane.py:192`), which `??` passes straight through and renders as
 * nothing at all.
 */
export function assetTitle(row: AssetSectionRow, untitledLabel: string): string {
  return row.display?.title?.trim() || untitledLabel;
}

/**
 * The accessible name for a row's SELECTION checkbox.
 *
 * The asset's title, disambiguated by the relationship type when there is one.
 *
 * Not just {@link assetTitle}: an asset may be linked to the same entity TWICE under
 * different relationship types, and the section renders one row per EDGE (`relationshipId`
 * is the row key). Two checkboxes named only by the asset's title would then be two controls
 * with the same accessible name — indistinguishable to a screen reader, and ambiguous to
 * `getByRole('checkbox', {name})`, which is how this repo drives a RAC checkbox.
 *
 * The two boxes still tick TOGETHER, because selection is keyed on `assetId` and the payload
 * carries asset ids (`uniqueItems` in the contract): a workflow acting on an asset does not
 * care which edge the reader clicked. So the duplication is correct behaviour and this makes
 * it legible rather than hiding it — the name says which link you are looking at, and both
 * boxes reflect the one selection.
 *
 * `humanizeFieldName` is deliberately NOT applied: it lives in the metadata model and would
 * make this module depend on it for one label. The raw slug is what the row's own role chip
 * shows before humanizing, and an accessible name is allowed to be terser than a visible one.
 */
export function selectionLabel(row: AssetSectionRow, untitledLabel: string): string {
  const title = assetTitle(row, untitledLabel);
  const relationshipType = row.relationshipType?.trim();
  const named = relationshipType ? `${title} (${relationshipType})` : title;
  // The POSITION disambiguates what the relationship type cannot. N appearances of one
  // person in one asset are N rows of the same title under the SAME type, so without the
  // offset a screen reader hears the identical name N times with nothing to choose by —
  // the duplicate-name problem this function exists to solve, one level deeper.
  const at = assetStartSeconds(row);
  return at === null ? named : `${named} ${formatEdgeOffset(at)}`;
}

/**
 * Seconds into the asset where this APPEARANCE starts, or `null`.
 *
 * Read from the EDGE (`row.metadata`), which `section_assets.py` already puts on every row
 * verbatim — `convert_case=False`, so the key is the `startTime` the graph wrote and not a
 * camel-mangled variant. Nothing had to change on the wire for this.
 *
 * This is what makes a repeated asset legible. The section is one row per EDGE (the React
 * key is `relationshipId`), so a person who speaks eleven times in one programme is
 * eleven rows of the same asset — which read as a bug until each row says WHERE it is and
 * links there.
 */
/**
 * Whether a section's rows are APPEARANCES rather than assets: some asset is reached by more
 * than one edge, or the edges carry an in-point. The section's count is a count of edges, so
 * in that case it must not be labelled as assets.
 */
export function countsAppearances(rows: readonly AssetSectionRow[]): boolean {
  const seen = new Set<string>();
  for (const row of rows) {
    if (seen.has(row.assetId) || assetStartSeconds(row) !== null) return true;
    seen.add(row.assetId);
  }
  return false;
}

export function assetStartSeconds(row: AssetSectionRow): number | null {
  return edgeTimeToSeconds(row.metadata?.startTime);
}

/**
 * Seconds into the asset where this appearance ends, or `null`.
 *
 * Only meaningful ABOVE the start, and the caller is expected to pass both or neither: the
 * asset route ignores `te` unless it is greater than `t`, so an end alone is silently
 * dropped rather than honoured.
 */
export function assetEndSeconds(row: AssetSectionRow): number | null {
  const end = edgeTimeToSeconds(row.metadata?.endTime);
  if (end === null) return null;
  const start = assetStartSeconds(row);
  return start !== null && end <= start ? null : end;
}

/** The edge type that ties an interview to the programme it was found in. */
export const INTERVIEW_EDGE_TYPE = 'contains-interview';

/**
 * The parts of this appearance in seconds: the edge's own `parts` (a joined interview's,
 * ), else the one span `[start, end]` for an interview edge, else `null`. The
 * single span is still sent for an interview, so the player labels its bar "Interview".
 */
export function assetPartsSeconds(row: AssetSectionRow): EdgePartSeconds[] | null {
  const parts = edgePartsToSeconds(row.metadata?.parts);
  if (parts) return parts;
  const start = assetStartSeconds(row);
  const end = start === null ? null : assetEndSeconds(row);
  if (row.relationshipType === INTERVIEW_EDGE_TYPE && start !== null && end !== null) {
    return [{ startSeconds: start, endSeconds: end }];
  }
  return null;
}

/** The asset route's search for this appearance: `t`, `te` and `parts` when known. */
export interface AssetLinkSearch {
  t?: number;
  te?: number;
  parts?: string;
  /** The range start when the link opens later (at an interview's guest start). */
  ts?: number;
  /** The guest's first turn, marked "guest joins" in the scrubber. */
  gj?: number;
}

/** The edge type that ties a story to an hour it has parts in. */
export const STORY_EDGE_TYPE = 'contains-story';

/**
 * Where a link to this appearance opens: at its start, with its end and (for an
 * interview) its parts, so the asset page marks the range in its scrubber. Empty when the
 * edge carries no time: the asset opens at its start.
 */
export function assetLinkSearch(row: AssetSectionRow): AssetLinkSearch {
  const t = assetStartSeconds(row);
  if (t === null) return {};
  const te = assetEndSeconds(row);
  const parts = te === null ? undefined : serializeRangeParts(assetPartsSeconds(row));
  // An interview opens at its guest's first turn, with the range from its start.
  const guest = edgeGuestSeconds(row.metadata, t, te);
  return {
    t: guest ?? t,
    ...(guest === null ? {} : { ts: t, gj: guest }),
    ...(te === null ? {} : { te }),
    ...(parts === undefined ? {} : { parts }),
  };
}

/**
 * An offset as `mm:ss` / `h:mm:ss`, for a label rather than for display.
 *
 * A local truncating formatter rather than `formatTimecode` from `shared/utils/format`,
 * because that module imports `@/i18n` and this one is the pure model — the same trade
 * {@link selectionLabel} already refuses for `humanizeFieldName`. Components that RENDER a
 * timecode use the shared formatter; this exists so the accessible name can carry the
 * offset without the model acquiring a provider.
 *
 * Truncating, not rounding, matches the shared formatter: this names an IN POINT, and
 * rounding 5948 ms up to `00:06` names a moment the viewer has to scrub back to find.
 */
export function formatEdgeOffset(seconds: number): string {
  const total = Math.floor(seconds);
  const hours = Math.floor(total / 3600);
  const mm = String(Math.floor((total % 3600) / 60)).padStart(2, '0');
  const ss = String(total % 60).padStart(2, '0');
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** The unsigned `/media/thumb/*` path, or `null`. See `AssetTile`'s doc. */
export function assetThumbnail(row: AssetSectionRow): string | null {
  const thumbnail = row.display?.thumbnail;
  return typeof thumbnail === 'string' && thumbnail.trim() !== '' ? thumbnail : null;
}

// Type glyphs

/**
 * The glyph vocabulary — deliberately smaller than either asset-type vocabulary,
 * because a glyph is a silhouette and three near-identical document icons say nothing.
 */
export type AssetGlyphKey =
  'video' | 'audio' | 'image' | 'document' | 'model' | 'archive' | 'code' | 'file';

/**
 * `ASSET_TYPE_MAP`'s frontend `AssetType` → the glyph set.
 *
 * The fold is the whole reason this table is separate from `ASSET_TYPE_MAP`: `pdf`,
 * `cad`, `vector` and `document` are one silhouette, and `3d` reads as a solid.
 */
const GLYPH_BY_ASSET_TYPE: Readonly<Record<string, AssetGlyphKey>> = {
  video: 'video',
  audio: 'audio',
  image: 'image',
  '3d': 'model',
  // Projects keep the solid model glyph they had when ASSET_TYPE_MAP folded
  // them to '3d' — the Blender thumbnail chain renders them like models.
  project: 'model',
  code: 'code',
  archive: 'archive',
  pdf: 'document',
  cad: 'document',
  vector: 'document',
  document: 'document',
  // Captions/subtitles share the document silhouette (matches
  // CARD_MEDIA_REGISTRY, which renders them with the document card).
  timed_text: 'document',
};

/**
 * The glyph key for a wire `MediaType` value.
 *
 * Three vocabularies are in play and they do not match: the wire's backend
 * `MediaType` (10 members — what `display.assetType` and `byType[].assetType` carry),
 * the frontend `AssetType` union (the asset-DETAIL vocabulary), and the
 * AC's 4 named chips. Rather than write a second wire vocabulary this normalises
 * through the exported `ASSET_TYPE_MAP` and then folds — so `model` and `project`
 * follow that map to `3d` (and therefore to one solid glyph), and `timed_text`
 * (including the legacy `caption` spelling, an alias in the map) to the document
 * glyph, automatically. An empty string is a never-resolved TOMBSTONE, not an
 * unknown type, and both land on the generic file glyph.
 */
export function assetTypeGlyphKey(wireType: string | null | undefined): AssetGlyphKey {
  const raw = (wireType ?? '').trim().toLowerCase();
  if (raw === '') return 'file';
  const mapped = ASSET_TYPE_MAP[raw];
  return (mapped ? GLYPH_BY_ASSET_TYPE[mapped] : undefined) ?? 'file';
}

/**
 * Project one section row onto the shared {@link AssetCardData} contract.
 *
 * This is what lets an entity page render the SAME asset card the assets screen does,
 * without a per-row fetch. `RelatedAssetsSection` reaches the same destination via
 * `useAsset(assetId)` + `transformAssetToCardData`, which it can afford because it renders a
 * handful of rows; a section is paged and its route docstring forbids touching the asset
 * domain at all, so a per-card read here would be exactly the waterfall the page-open fan-out exists to
 * prevent.
 *
 * ## What is honestly absent, and why nothing is invented for it
 *
 * `build_asset_display` (`read_plane.py`) emits four keys — `title`, `thumbnail`,
 * `asset_type`, `tombstone`. So `fileSize`, `dimensions`, `duration` and `owner` are simply
 * not here, and they are left UNDEFINED rather than filled with placeholders: every one of
 * them is omit-empty in `CardMetadata`, so an absent field renders nothing while a fabricated
 * `"—"` would render a claim. `dateCreated` / `dateModified` are `''` for the same reason —
 * the row's `createdAt` is when the LINK was made, not when the asset was, and putting a
 * relationship's date in an asset's "Created" row would be a plausible wrong answer.
 *
 * `fileType` carries the wire type verbatim (`image`, `video`) rather than a translated
 * label: this module is deliberately free of `@/i18n` (see the module docstring), and the
 * card renders it as the media badge where the raw kind is already the whole message.
 */
function cueOf(row: AssetSectionRow): Partial<AssetCardData> {
  const start = assetStartSeconds(row);
  if (start === null) return {};
  const end = assetEndSeconds(row);
  const parts = end === null ? null : assetPartsSeconds(row);
  // An interview edge's guest start: the tile opens there and still marks the lead-in.
  const guest = edgeGuestSeconds(row.metadata, start, end);
  return {
    cueSeconds: guest ?? start,
    ...(end === null ? {} : { cueEndSeconds: end }),
    ...(parts ? { cueParts: parts } : {}),
    ...(guest === null ? {} : { cueRangeStartSeconds: start, cueGuestSeconds: guest }),
    ...(row.relationshipType === STORY_EDGE_TYPE ? { cueRangeKind: 'story' as const } : {}),
  };
}

export function toAssetCardData(row: AssetSectionRow, untitledLabel: string): AssetCardData {
  const wireType = row.display?.assetType ?? '';
  return {
    id: row.assetId,
    filename: assetTitle(row, untitledLabel),
    fileType: wireType,
    type: ASSET_TYPE_MAP[wireType.trim().toLowerCase()] ?? 'unknown',
    thumbnail: assetThumbnail(row) ?? undefined,
    // Where this appearance sits, so the tile's player opens there and marks its range.
    ...cueOf(row),
    // The link's date is not the asset's — see above.
    dateCreated: '',
    dateModified: '',
  };
}

/**
 * Glyph key → icon. Icon REFERENCES, so this is data and belongs in the model beside
 * the fold that chooses it; the painting is `AssetTile`'s.
 *
 * **No per-asset-type colour.** The identity hue system is entity-type-only and
 * gate-covered for exactly 8 seeded slots, so inventing asset-type hues
 * would be new colour OUTSIDE the contrast gate. A glyph plus the existing semantic
 * `Chip` variants is the whole treatment.
 */
export const ASSET_GLYPHS: Readonly<Record<AssetGlyphKey, LucideIcon>> = {
  video: FileVideo,
  audio: FileAudio,
  image: FileImage,
  document: FileText,
  model: Box,
  archive: FileArchive,
  code: FileCode,
  file: File,
};

// Aspect

/**
 * `section.style.aspect` → a LITERAL Tailwind class.
 *
 * Tailwind has no safelist in this repo, so `aspect-[${x}]` silently produces no
 * styling at all — the class has to be a literal in a record,
 * keyed by the contract's closed enum.
 */
export const ASSET_ASPECT_CLASSES: Readonly<
  Record<NonNullable<ViewSectionStyle['aspect']>, string>
> = {
  '16:9': 'aspect-[16/9]',
  '16:10': 'aspect-[16/10]',
  '4:5': 'aspect-[4/5]',
  '2:3': 'aspect-[2/3]',
};

/**
 * The default applied IN CODE, the same precedent as `header.aspect`.
 *
 * `16:9` because a mixed asset gallery is mostly video and image thumbs, and a 2:3
 * poster default would letterbox most of them.
 */
export const DEFAULT_ASSET_ASPECT = '16:9' as const;

/**
 * The section's authored aspect, folded to the nearest {@link AspectRatio} the shared card
 * understands.
 *
 * Two vocabularies meet here and neither is wrong: a view author picks from
 * `16:9 | 16:10 | 4:5 | 2:3` (the contract's presentation presets), while `CardMedia` locks
 * its box with `portrait` (3/4) | `square` (1/1) | `landscape` (16/9) — a CSS
 * `aspect-ratio`, which is what keeps virtualized rows at deterministic heights.
 *
 * The fold is by NEAREST ratio rather than by name, so a `16:10` gallery stays wide and a
 * `2:3` one stays tall:
 *
 * | Authored | Ratio | Folds to | Ratio |
 * |---|---|---|---|
 * | `16:9` | 1.78 | `landscape` | 1.78 |
 * | `16:10` | 1.60 | `landscape` | 1.78 |
 * | `4:5` | 0.80 | `portrait` | 0.75 |
 * | `2:3` | 0.67 | `portrait` | 0.75 |
 *
 * `square` is unreachable, and deliberately so: no authored preset is near 1:1, and mapping
 * something to it to "use the whole enum" would make a gallery squarer than its author asked
 * for. The exact authored ratio is still available as a literal class from
 * {@link assetAspectClass} for anything painting a box outside a card.
 */
export function assetCardAspectRatio(section: ViewSectionDefinition): AspectRatio {
  const aspect = section.style?.aspect ?? DEFAULT_ASSET_ASPECT;
  return aspect === '4:5' || aspect === '2:3' ? 'portrait' : 'landscape';
}
/** The tile thumb's aspect class for a section. */
export function assetAspectClass(section: ViewSectionDefinition): string {
  const aspect = section.style?.aspect;
  return ASSET_ASPECT_CLASSES[aspect ?? DEFAULT_ASSET_ASPECT] ?? ASSET_ASPECT_CLASSES['16:9'];
}

// Density

/**
 * The density the card surfaces use when a section authors none.
 *
 * `compact` because these are SECTIONS on an entity page, not a browse grid: the two
 * card-driven relationship renderers both hardcoded `density: 'compact'` before this
 * existed, so the code default is the behaviour that shipped.
 */
export const DEFAULT_SECTION_DENSITY = 'compact' as const;

/**
 * `section.style.density` → the card config's density.
 *
 * This reader is why the contract's `density` enum is not an inert key. It was: the enum
 * was closed and validated, the two consumers passed a hardcoded `compact`, and an
 * authored `comfortable` did nothing — so an inspector control for it would have been a
 * dead affordance. One reader, two call sites, and the preset means something.
 */
export function densityOf(section: ViewSectionDefinition): 'compact' | 'comfortable' {
  return section.style?.density === 'comfortable' ? 'comfortable' : DEFAULT_SECTION_DENSITY;
}

/** Which of the asset table's optional columns the page draws. */
export interface AssetTableColumns {
  role: boolean;
  at: boolean;
  linked: boolean;
}

/**
 * The optional asset-table columns to draw. Name and Type always draw (a title and a type
 * token are never "no value"). Role, At and Linked drop when no loaded row has a value for
 * them. With `hideEmpty` off, or no rows loaded, all three draw: there is nothing to judge,
 * and the header should not jump when rows arrive.
 */
export function populatedAssetColumns(
  rows: readonly AssetSectionRow[],
  hideEmpty: boolean
): AssetTableColumns {
  if (!hideEmpty || rows.length === 0) return { role: true, at: true, linked: true };
  return {
    role: rows.some((row) => Boolean(row.relationshipType)),
    at: rows.some((row) => assetStartSeconds(row) !== null),
    linked: rows.some((row) => Boolean(row.createdAt)),
  };
}
