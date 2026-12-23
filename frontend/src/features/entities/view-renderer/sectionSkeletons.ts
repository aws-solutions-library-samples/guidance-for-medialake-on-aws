/**
 * Per-renderer skeleton heights. A lazy section reserves a deterministic estimate of its
 * content height, so a below-fold arrival cannot move anchors above it.
 *
 * `itemCount × height`, or a static height for components with no items. Every registry key
 * has an entry, pinned both directions by `__tests__/sectionSkeletons.test.ts` — a new key
 * cannot arrive without a height, and an entry cannot outlive its key.
 *
 * `chrome` is an optional addend for what a component draws around its items, defaulting to
 * 0 so an unmeasured component keeps the height it always reserved.
 *
 * `mode: 'grid'` reserves `ceil(itemCount / columns) × height`, because grid items wrap
 * rather than stack. {@link SKELETON_GRIDS} holds each grid's column counts and its literal
 * Tailwind class as one record so the two cannot drift, and the estimate divides by the
 * NARROW column count: under-reserving pushes everything below the section down when it
 * arrives, which is the failure this table exists to prevent, while over-reserving settles
 * inside the section.
 *
 * Two known residuals, uniform enough not to patch per component: `ViewSection` adds a
 * visible `<h2>` and a gap that the skeleton's `sr-only` label does not, and a grid tile's
 * height is really a function of column WIDTH (the 200px/190px values hold at one width),
 * which cannot be pinned without a measured width jsdom does not provide.
 */

import { logger } from '@/utils/logger';
import type { ContextSummary } from '../api';
import type { ViewComponentKey, ViewSectionDefinition } from './types';

/**
 * The route's `pageSize` ceiling (`section_common.py` `MAX_PAGE_SIZE`).
 *
 * It lives HERE rather than in a section model because {@link previewSizeOf} is the one
 * reader of every authored `previewSize`, and the bound has to apply to the reserved
 * height as well as to the request: `parse_page_size` **raises a 400 above it and never
 * clamps**, so an authored `previewSize: 500` was both a `pageSize=500` (a dead section
 * on page open, for the relationship half which applies no cap of its own) and a
 * `ceil(500 / 2) × 200` placeholder. Re-exported by `assets/assetSectionModel.ts`, which
 * is where the asset half's other bound lives.
 */
export const MAX_PAGE_SIZE = 100;

/** Degradations already reported, so a re-render does not re-report them. */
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
 * `resetAssetSectionWarnings`: "exactly one warning" is a claim about a run, and a
 * module-level set that outlived a test would make the second test asserting it see
 * zero. Production never calls this.
 */
export function resetSectionSkeletonWarnings(): void {
  reported.clear();
}

/** Where a component's itemCount comes from. `undefined` for static heights. */
export type SkeletonItemSource = 'previewSize' | 'boundFields' | 'ancestryChain';

/**
 * One grid, declared once: both column counts and the literal Tailwind class.
 *
 * Three facts that have to move together, so they are one object rather than a number in
 * a spec and a string in a lookup table. The previous shape kept `columns: 4` in the spec
 * and `4 → 'grid-cols-2 @min-[640px]:grid-cols-4'` in a separate record, which meant the estimate
 * divided by 4 while the rendered grid was 2 columns wide below `sm` — true at exactly one
 * breakpoint, and wrong in the UNDER-reserving direction there.
 */
export interface SkeletonGrid {
  /**
   * Columns below `sm` — **what the estimate divides by**.
   *
   * The narrow tier, deliberately: `ceil(items / narrowColumns)` is the MOST rows the
   * grid can wrap to, so the placeholder is never shorter than the content. A too-tall
   * placeholder collapses inside the section as it settles; a too-short one moves every
   * anchor beneath it.
   */
  narrowColumns: number;
  /** Columns at `sm` and up — the design width. Recorded, not used by the estimate. */
  wideColumns: number;
  /**
   * Columns at the WIDEST declared tier, when the class steps past {@link wideColumns}.
   *
   * A card grid has to keep stepping up on a large monitor or the cards simply get bigger:
   * three columns of square cards across a 1360px content region are ~450px each, half
   * again the ~340px the entities LIST draws at `xl:grid-cols-4`, and on an ultra-wide
   * display they keep growing without a further tier. Declared so the widest tier is
   * checkable against the class text like the other two, rather than living only in a
   * literal nobody verifies. Omitted when the class stops at the `sm` tier.
   */
  maxColumns?: number;
  /**
   * The LITERAL Tailwind class the renderer paints.
   *
   * Tailwind has no safelist in this repo, so `@min-[640px]:grid-cols-${n}` produces no styling at
   * all — the class must be a literal, and it must be the literal that names
   * {@link narrowColumns}, {@link wideColumns} and {@link maxColumns}.
   * `__tests__/sectionSkeletons.test.ts` pins that agreement for every registered grid.
   */
  className: string;
}

/** One row of the table. */
export interface SkeletonSpec {
  /**
   * `static` — one fixed height. `items` — `itemCount × height`. `grid` —
   * `ceil(itemCount / columns) × height`.
   *
   * **`grid` exists because `items` is wrong for a GRID**. `asset-gallery`
   * was `{mode:'items', height:200, defaultItemCount:4}` → 800px reserved for what
   * renders as a single ~200px row of four cards, a 600px OVER-reservation; the
   * relationship cards renderer had the identical defect at `6 × 190 = 1140px` for a
   * 6-card grid. Same reserved ≠ rendered defect as an under-reservation (the page
   * moves when a lazy section arrives), with the sign flipped.
   */
  mode: 'static' | 'items' | 'grid';
  /** px: the static height, or the per-row / per-card height. */
  height: number;
  /**
   * `mode: 'grid'` only — the ONE declaration of the grid this renderer paints.
   *
   * A {@link SkeletonGrid} carries both column counts AND the literal class together, so
   * a class and the number the estimate divides by cannot be changed independently.
   * Required whenever `mode` is `grid`; a grid-mode row without one is reported and
   * degrades to the items arithmetic rather than dividing by nothing.
   */
  grid?: SkeletonGrid;
  /** Only meaningful when `mode` is `items` or `grid`. */
  itemSource?: SkeletonItemSource;
  /**
   * The renderer default itemCount (EXPERIENCE → Relationship sections), or the
   * fallback when the definition does not say.
   */
  defaultItemCount?: number;
  /**
   * px of NON-ITEM chrome the mounted component renders around its rows.
   *
   * `itemCount × height` models rows and only rows, but a relationship section also
   * draws a count line above them, a `<thead>` if it is a table, and the overflow
   * footer below — roughly 70px on a table, none of it reserved, all of it absorbed
   * as a jump when a below-fold section arrives lazily.
   *
   * **Defaults to 0**, deliberately: every component whose chrome nobody has
   * measured keeps exactly the height it reserved before, so this addend can never
   * silently move a metadata section. See {@link RELATIONSHIP_LIST_CHROME} /
   * {@link RELATIONSHIP_TABLE_CHROME} for the two that are measured.
   */
  chrome?: number;
  /**
   * BYTES one item of this renderer costs the resolved payload.
   *
   * The other half of the same UX table this module's heights come from, added
   * for the builder's budget readout. It lives HERE, beside the height it
   * shares an `itemCount` with, for the reason the module doc gave when it deferred
   * them: a weight in the builder and a height here would be two tables to keep in
   * step, and `__tests__/sectionSkeletons.test.ts` already gates this one against the
   * component registry in both directions.
   *
   * Omitted on `static` rows, where {@link SkeletonSpec.staticWeight} is the whole cost.
   */
  itemWeight?: number;
  /**
   * BYTES this renderer costs REGARDLESS of item count.
   *
   * The map's tiles are 250KB whether it plots one pin or none; a sequence strip and a
   * help block are 5KB of chrome. Every row carries one, including the item-bearing
   * ones — a table with `previewSize: 0` still ships its head and its count line.
   */
  staticWeight: number;
}

// The literals a relationship section's chrome composes from

/*
  Class literals, converted once at the default 16px root, so a height is derived
  from the same numbers the components author rather than pasted as a magic value.
  jsdom resolves none of these, so `__tests__/sectionSkeletons.test.ts` pins the
  compositions by VALUE instead of measuring them.
*/

/** `py-1.5` / `pt-1.5` — 0.375rem. */
const SPACE_1_5 = 6;
/** `mt-2` / `space-y-2` — 0.5rem. */
const SPACE_2 = 8;
/** `border-b` / `border-t` — one hairline. */
const HAIRLINE = 1;
/** `text-micro-1` line-height — 0.875rem (pinned in `contrast-audit.test.ts`). */
const MICRO_1_LINE = 14;
/** `text-micro-2` line-height — 0.75rem. */
const MICRO_2_LINE = 12;
/** `py-1` — 0.25rem. */
const SPACE_1 = 4;
/** `py-0.5` — 0.125rem. */
const SPACE_0_5 = 2;
/** `text-xs` line-height — `calc(1 / .75)` × 0.75rem = 1rem. */
const TEXT_XS_LINE = 16;

/**
 * One `relationship-table` row, as `RelationshipTableSection` composes it.
 *
 * `py-1.5` top and bottom, a provenance cell that is TWO lines (the actor at micro-1
 * over "linked {date}" at micro-2), and the row's own `border-b`. It was declared as
 * a flat 36 while rendering 39 — a default 6-row table under-reserved by 18px on the
 * rows alone, before any of the chrome below.
 */
export const RELATIONSHIP_TABLE_ROW_HEIGHT = SPACE_1_5 * 2 + MICRO_1_LINE + MICRO_2_LINE + HAIRLINE;

/** `RelationshipCount` — one micro-1 line above the body. */
const RELATIONSHIP_COUNT_LINE = MICRO_1_LINE;

/** `RelationshipFooter` — `mt-2`, `border-t`, `pt-1.5`, one micro-1 line. */
const RELATIONSHIP_FOOTER = SPACE_2 + HAIRLINE + SPACE_1_5 + MICRO_1_LINE;

/** The table's `<thead>` row — `py-1.5`, one micro-1 line, `border-b`. */
const RELATIONSHIP_TABLE_HEAD = SPACE_1_5 * 2 + MICRO_1_LINE + HAIRLINE;

/** Count line + footer: what every non-table relationship renderer adds to its rows. */
export const RELATIONSHIP_LIST_CHROME = RELATIONSHIP_COUNT_LINE + RELATIONSHIP_FOOTER;

/** Count line + `<thead>` + footer. */
export const RELATIONSHIP_TABLE_CHROME = RELATIONSHIP_LIST_CHROME + RELATIONSHIP_TABLE_HEAD;

// The literals an asset section's chrome composes from

/** One inert `Chip size="sm"` — `py-0.5` around a `text-xs` line, plus its border. */
const CHIP_SM_HEIGHT = SPACE_0_5 * 2 + TEXT_XS_LINE + HAIRLINE * 2;

/**
 * The asset filter-chip row — `py-1` around a micro-1 label, plus the chip's border.
 *
 * **The chip row is section CONTENT and belongs in the addend.** It renders
 * unconditionally: all five fixed type chips are always drawn (a type with no
 * `byType` row shows `0` and stays enabled), so this is never zero. Authored
 * saved-filter chips join the SAME row — DESIGN draws one chip row — so an ordinary
 * section spends exactly this much and only a long chip row wraps beyond it.
 */
const ASSET_CHIP_ROW = SPACE_1 * 2 + MICRO_1_LINE + HAIRLINE * 2;

/**
 * One `asset-table` row, as `AssetTableSection` composes it.
 *
 * `py-1.5` top and bottom around the tallest cell — the role tag, an inert
 * `Chip size="sm"` — plus the row's own `border-b`. The role chip, not the text, is
 * what sets the height: a micro-1 line is 14px and the chip is 22px.
 */
export const ASSET_TABLE_ROW_HEIGHT = SPACE_1_5 * 2 + CHIP_SM_HEIGHT + HAIRLINE;

/** `AssetCount` — one micro-1 line above the chip row. */
const ASSET_COUNT_LINE = MICRO_1_LINE;

/** The asset table's `<thead>` row — same composition as the relationship table's. */
const ASSET_TABLE_HEAD = RELATIONSHIP_TABLE_HEAD;

/** Count line + chip row + footer: what an asset gallery adds to its tiles. */
export const ASSET_GALLERY_CHROME = ASSET_COUNT_LINE + ASSET_CHIP_ROW + RELATIONSHIP_FOOTER;

/** Count line + chip row + `<thead>` + footer. */
export const ASSET_TABLE_CHROME = ASSET_GALLERY_CHROME + ASSET_TABLE_HEAD;

// Grid columns — one number per grid renderer, read by BOTH sides

/**
 * Every grid this feature paints, one {@link SkeletonGrid} each.
 *
 * The registry is the whole contract between this module and a grid renderer: the
 * renderer paints `className` (via {@link sectionGridClass}) and the estimate divides by
 * `narrowColumns`, and neither can be changed without the other because they are the same
 * declaration. A grid class that lives in a component instead of here is a grid that can
 * drift away from its own placeholder — which is why `hierarchy-cards`, whose class was
 * hardcoded, is registered too.
 */
/**
 * The column ladder EVERY square-card grid uses.
 *
 * ONE declaration, because "how big is a card on a detail page" must not be a per-section
 * decision: two sections on one page that stepped differently would draw two different card
 * sizes side by side, and a third section added later would guess. Card width IS card size
 * here (`ENTITY_CARD_ASPECT` is square), so the ladder is the size control.
 *
 * It keeps stepping to 8 because the detail page's content region is full-bleed while the
 * entities LIST grid sits in a narrower max-width column — so matching the list's card size
 * needs MORE columns here than the list itself draws. Measured against the deployed list:
 * 1440 → 244/253px, 1920 → 282/245px, 2560 → 282/292px.
 *
 * A LITERAL, not a template: Tailwind has no safelist in this repo, so a composed class
 * name produces no styling at all.
 */
const SQUARE_CARD_TIERS =
  'grid-cols-2 @min-[640px]:grid-cols-3 @min-[900px]:grid-cols-4 @min-[1200px]:grid-cols-5 @min-[1600px]:grid-cols-6 @min-[1900px]:grid-cols-7 @min-[2200px]:grid-cols-8';

/**
 * The same discipline for 16:9 ASSET tiles.
 *
 * Same escalation, one tier wider at the `sm` step: a 16:9 tile is shorter than a square
 * card at the same width, so four of them read comfortably where four square cards would
 * not. Everything above that is identical, which is the point — related assets stopped at
 * four columns and the tiles grew with the page, which was the one section on the interview
 * page still ballooning.
 */
const ASSET_TILE_TIERS =
  'grid-cols-2 @min-[640px]:grid-cols-4 @min-[1200px]:grid-cols-5 @min-[1600px]:grid-cols-6 @min-[1900px]:grid-cols-7 @min-[2200px]:grid-cols-8';

export const SKELETON_GRIDS = {
  /** The asset gallery's tile grid — related assets. */
  assetGallery: {
    narrowColumns: 2,
    wideColumns: 4,
    maxColumns: 8,
    className: ASSET_TILE_TIERS,
  },
  /**
   * `relationship-list`'s `cards` / `map-linked-cards` grid — the ENTITY cards.
   *
   * Steps to 8 so the cards stay the size they are on the entities list instead of
   * inflating with the container. The card is square (`ENTITY_CARD_ASPECT`), so column
   * width IS card size, and the detail page's content region is full-bleed while the
   * list's grid sits in a narrower max-width column — which is why matching the list
   * needs MORE columns here than the list itself draws, not the same number.
   *
   * Measured against the deployed list, card width in px (detail / list): 1440 → 244/253,
   * 1920 → 282/245, 2560 → 282/292 with the 8-column tier. Before the stepping, 2560 drew
   * 389px cards against the list's 292.
   */
  relationshipCards: {
    narrowColumns: 2,
    wideColumns: 3,
    maxColumns: 8,
    className: SQUARE_CARD_TIERS,
  },
  /**
   * `relationship-list`'s `chips` pill grid. Pills are laid out as a grid rather than
   * a wrapping flex row precisely so the reservation stays computable: a wrapping row's
   * height depends on every label's width, which jsdom cannot measure and the table
   * cannot pin. Three across on the narrow tier because a pill is a third the width of
   * a poster card.
   */
  relationshipChips: {
    narrowColumns: 3,
    wideColumns: 4,
    maxColumns: 10,
    className:
      'grid-cols-3 @min-[640px]:grid-cols-4 @min-[1000px]:grid-cols-6 @min-[1500px]:grid-cols-8 @min-[2000px]:grid-cols-10',
  },
  /**
   * `relationship-list`'s `tiles` grid: small square tiles, about TWICE the density of the
   * `cards` ladder at every tier (cards 2 / 3 / 4 / 5 / 6 / 7 / 8 across, tiles 4 / 6 / 8 /
   * 10 / 12 / 14 / 16), so a counterpart with art of its own still reads as a picture but
   * a long list of them is a glance rather than a scroll.
   */
  relationshipTiles: {
    narrowColumns: 4,
    wideColumns: 6,
    maxColumns: 16,
    className:
      'grid-cols-4 @min-[640px]:grid-cols-6 @min-[900px]:grid-cols-8 @min-[1200px]:grid-cols-10 @min-[1600px]:grid-cols-12 @min-[1900px]:grid-cols-14 @min-[2200px]:grid-cols-16',
  },
  /**
   * `hierarchy-cards`' ancestor-card grid.
   *
   * The SAME ladder as the relationship cards, because it draws the same card: an ancestor
   * and a participant are both entity cards, and a page showing both must not size them
   * differently.
   */
  hierarchyCards: {
    narrowColumns: 2,
    wideColumns: 3,
    maxColumns: 8,
    className: SQUARE_CARD_TIERS,
  },
} as const satisfies Readonly<Record<string, SkeletonGrid>>;

/**
 * The class a `grid` with no registered {@link SkeletonGrid} falls back to, and the class
 * a NON-grid section gets if something asks it for one.
 *
 * Two columns, not one: both registered grids' narrow tier is two, so this is the base the
 * feature's grids actually share — and a bare `grid` with no `grid-cols-*` renders a single
 * column, which is the shape nothing here wants. The previous doc called this "the
 * single-column base" while the code returned `grid-cols-2`; the code was right and the
 * doc is now what changed.
 */
export const SKELETON_GRID_BASE_CLASS = 'grid-cols-2';

// Payload weights

/*
  Bytes, expressed as KB × 1024 so the source table's numbers are readable in the
  literal rather than pre-multiplied. The heights above are px and these are bytes;
  they share only `itemCount`, which is why they share a row.

  Two rows differ from the UX table on purpose, and the code is right in both cases:

  - the table says a relationship table row is 36px. It is 39px
    ({@link RELATIONSHIP_TABLE_ROW_HEIGHT}), corrected here after being
    found to under-reserve by 18px on a default six-row table. Only the KB figure is
    taken from the table.
  - the table lists gallery cards and relationship cards per ITEM, which is true of
    their bytes but not of their height: both are `mode: 'grid'`, so the height divides
    by columns while the weight does not. Bytes do not reflow.
*/

const KB = 1024;

/** A metadata line — one label/value pair. */
const WEIGHT_METADATA_LINE = 0.5 * KB;
/** One relationship/asset TABLE row. */
const WEIGHT_TABLE_ROW = 2 * KB;
/** One relationship LIST row. */
const WEIGHT_LIST_ROW = 3 * KB;
/** One relationship CARD (2:3 poster + its counterpart sub-doc). */
const WEIGHT_CARD = 15 * KB;
/** One asset gallery card (thumbnail srcset dominates). */
const WEIGHT_GALLERY_CARD = 40 * KB;
/** One timeline marker. */
const WEIGHT_TIMELINE_MARKER = 1 * KB;
/** One graph node in the neighbourhood response — a display snapshot plus its edges. */
const WEIGHT_GRAPH_NODE = 2 * KB;
/** Map tiles — paid whether or not a pin plots. */
const WEIGHT_MAP_STATIC = 250 * KB;
/** The default static cost of a renderer's own chrome. */
const WEIGHT_STATIC_DEFAULT = 5 * KB;

/**
 * The payload-estimate warning threshold: 1.5MB.
 *
 * A THRESHOLD, not a block. Nothing refuses a save or a publish for weight — the
 * readout says so and the author decides, which is why this lives beside the weights
 * rather than in the publish gate.
 */
export const PAYLOAD_WARNING_BYTES = 1.5 * 1024 * 1024;

/**
 * The timeline's item cap (`min(markers, 20)`).
 *
 * The timeline is `mode: 'static'` for HEIGHT — it reserves one 120px block whatever
 * it plots — but its payload is per marker, so the two halves of its row genuinely
 * disagree about item count. That is a property of the renderer rather than a gap in
 * the table, and it is why the estimate reads item counts through
 * {@link payloadItemCount} instead of reusing the height's `itemSource`.
 */
export const TIMELINE_MARKER_CAP = 20;

/**
 * THE table. Keys MUST equal the component registry's keys, both directions.
 *
 * Ordered exactly as the registry (and therefore the contract enum) orders them,
 * so a diff against either reads top-to-bottom.
 */
export const SECTION_SKELETONS: Record<ViewComponentKey, SkeletonSpec> = {
  'metadata-table': {
    mode: 'items',
    height: 26,
    itemSource: 'boundFields',
    defaultItemCount: 4,
    itemWeight: WEIGHT_METADATA_LINE,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  'field-group': {
    mode: 'items',
    height: 26,
    itemSource: 'boundFields',
    defaultItemCount: 4,
    itemWeight: WEIGHT_METADATA_LINE,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  // One row of label-over-value facts: `micro-1` label + `text-xs` value + the flex gap,
  // reserved as ONE row (a narrow width wraps and settles inside the section).
  'facts-strip': {
    mode: 'static',
    height: MICRO_1_LINE + TEXT_XS_LINE + 2,
    itemWeight: WEIGHT_METADATA_LINE,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  // A GRID, not a list: four tiles are two ~200px rows at the narrow tier
  // and one at the design width, never the four `mode: 'items'` reserved.
  'asset-gallery': {
    mode: 'grid',
    height: 200,
    grid: SKELETON_GRIDS.assetGallery,
    itemSource: 'previewSize',
    defaultItemCount: 4,
    chrome: ASSET_GALLERY_CHROME,
    itemWeight: WEIGHT_GALLERY_CARD,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  'asset-table': {
    mode: 'items',
    height: ASSET_TABLE_ROW_HEIGHT,
    itemSource: 'previewSize',
    defaultItemCount: 6,
    chrome: ASSET_TABLE_CHROME,
    itemWeight: WEIGHT_TABLE_ROW,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  // The `list` renderer. `cards` / `map-linked-cards` branch to
  // RELATIONSHIP_CARDS_SKELETON — the one renderer-dependent row in the table.
  'relationship-list': {
    mode: 'items',
    height: 44,
    itemSource: 'previewSize',
    defaultItemCount: 8,
    chrome: RELATIONSHIP_LIST_CHROME,
    itemWeight: WEIGHT_LIST_ROW,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  'relationship-table': {
    mode: 'items',
    height: RELATIONSHIP_TABLE_ROW_HEIGHT,
    itemSource: 'previewSize',
    defaultItemCount: 6,
    chrome: RELATIONSHIP_TABLE_CHROME,
    itemWeight: WEIGHT_TABLE_ROW,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  'sequence-strip': { mode: 'static', height: 90, staticWeight: WEIGHT_STATIC_DEFAULT },
  // `static` for HEIGHT and per-marker for BYTES — see {@link TIMELINE_MARKER_CAP}.
  timeline: {
    mode: 'static',
    height: 120,
    itemWeight: WEIGHT_TIMELINE_MARKER,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  // One 28px track (name line + 12px lane + gap) per link, preview default 8, plus the
  // count-free list chrome and the 14px axis line above the tracks.
  'segment-bar': {
    mode: 'items',
    height: 28,
    itemSource: 'previewSize',
    defaultItemCount: 8,
    chrome: RELATIONSHIP_FOOTER + MICRO_1_LINE,
    itemWeight: WEIGHT_LIST_ROW,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  // Hole #1 in the source table — see the module doc.
  //
  // The THIRD grid, and the one the first grid fix left behind: `HierarchyCardsSection` paints
  // `grid grid-cols-2 @min-[640px]:grid-cols-3`, so three ancestor cards are two rows at the narrow
  // tier and one at the design width, never the three `mode: 'items'` reserved (270px for
  // a 90–180px grid). Its class was also the only grid class in the feature this registry
  // did not own, which made it the one grid that could still drift from its own estimate —
  // in a story whose stated reason for the registry is exactly that drift.
  'hierarchy-cards': {
    mode: 'grid',
    height: 90,
    grid: SKELETON_GRIDS.hierarchyCards,
    itemSource: 'ancestryChain',
    defaultItemCount: 3,
    itemWeight: WEIGHT_CARD,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  map: { mode: 'static', height: 300, staticWeight: WEIGHT_MAP_STATIC },
  // Hole #2 in the source table — see the module doc.
  'graph-launcher': { mode: 'static', height: 90, staticWeight: WEIGHT_STATIC_DEFAULT },
  // The inline neighbourhood surface: one reserved canvas whatever it plots, like the
  // timeline, and its payload is per NODE rather than per row. 420px is the panel's
  // expanded-on-load height (it renders shown, not collapsed — its own doc's decision),
  // so reserving the collapsed chrome alone would push the page down on arrival.
  'entity-graph': {
    mode: 'static',
    height: 420,
    itemWeight: WEIGHT_GRAPH_NODE,
    staticWeight: WEIGHT_STATIC_DEFAULT,
  },
  'help-block': { mode: 'static', height: 90, staticWeight: WEIGHT_STATIC_DEFAULT },
};

/**
 * `relationship-list` rendered as cards (or map-linked cards): a representative
 * 190px per 2:3 content-sized card, preview default 6, plus the same count line
 * and footer the list draws. The rendered cards may vary with authored metadata;
 * this value is a loading estimate, not a reserved card height.
 *
 * **`mode: 'grid'` now.** It shipped as `mode: 'items'`, so six cards in a
 * three-column grid reserved `6 × 190 = 1140px` for what renders as two ~190px rows —
 * a 760px over-reservation, the identical defect as `asset-gallery`'s 800px one and one
 * line away from it. Correcting the asset half while leaving a known 1140px error two
 * lines above it is not defensible, so both moved together.
 */
export const RELATIONSHIP_CARDS_SKELETON: SkeletonSpec = {
  mode: 'grid',
  height: 190,
  grid: SKELETON_GRIDS.relationshipCards,
  itemSource: 'previewSize',
  defaultItemCount: 6,
  chrome: RELATIONSHIP_LIST_CHROME,
  itemWeight: WEIGHT_CARD,
  staticWeight: WEIGHT_STATIC_DEFAULT,
};

/**
 * `relationship-list` rendered as chips: a 40px type-tinted pill per counterpart, for
 * entities that have no art of their own (topics). Preview default 12 — three or four to
 * a row, so a dozen is three rows, about the height of ONE row of poster cards.
 */
export const RELATIONSHIP_CHIPS_SKELETON: SkeletonSpec = {
  mode: 'grid',
  height: 40,
  grid: SKELETON_GRIDS.relationshipChips,
  itemSource: 'previewSize',
  defaultItemCount: 12,
  chrome: RELATIONSHIP_LIST_CHROME,
  itemWeight: WEIGHT_LIST_ROW,
  staticWeight: WEIGHT_STATIC_DEFAULT,
};

/**
 * `relationship-list` rendered as tiles: a ~104px square tile (thumbnail over a name and one
 * subtitle line), preview default 12. At the narrow tier that is three rows.
 */
export const RELATIONSHIP_TILES_SKELETON: SkeletonSpec = {
  mode: 'grid',
  height: 104,
  grid: SKELETON_GRIDS.relationshipTiles,
  itemSource: 'previewSize',
  defaultItemCount: 12,
  chrome: RELATIONSHIP_LIST_CHROME,
  itemWeight: WEIGHT_LIST_ROW,
  staticWeight: WEIGHT_STATIC_DEFAULT,
};

/**
 * `relationship-list`'s `parts` renderer: one row per story part with a kind badge, the
 * time range, the name and two clamped description lines, so taller than a list row.
 * `proposals` rows are list rows and keep the list skeleton.
 */
export const RELATIONSHIP_PARTS_SKELETON: SkeletonSpec = {
  mode: 'items',
  height: 72,
  itemSource: 'previewSize',
  defaultItemCount: 8,
  chrome: RELATIONSHIP_LIST_CHROME,
  itemWeight: WEIGHT_LIST_ROW,
  staticWeight: WEIGHT_STATIC_DEFAULT,
};

/** Fallback for a component this build has no entry for (an unknown key). */
export const UNKNOWN_COMPONENT_SKELETON: SkeletonSpec = {
  mode: 'static',
  height: 90,
  staticWeight: WEIGHT_STATIC_DEFAULT,
};

/** The spec for a section, applying the one renderer-dependent branch. */
export function sectionSkeletonSpec(section: ViewSectionDefinition): SkeletonSpec {
  const renderer = section.relationshipProfile?.renderer;
  if (
    section.component === 'relationship-list' &&
    (renderer === 'cards' || renderer === 'map-linked-cards')
  ) {
    return RELATIONSHIP_CARDS_SKELETON;
  }
  if (section.component === 'relationship-list' && renderer === 'chips') {
    return RELATIONSHIP_CHIPS_SKELETON;
  }
  if (section.component === 'relationship-list' && renderer === 'tiles') {
    return RELATIONSHIP_TILES_SKELETON;
  }
  if (section.component === 'relationship-list' && renderer === 'parts') {
    return RELATIONSHIP_PARTS_SKELETON;
  }
  const spec = SECTION_SKELETONS[section.component as ViewComponentKey];
  return spec ?? UNKNOWN_COMPONENT_SKELETON;
}

/** A positive integer, or `null`. Guards author/wire values before arithmetic. */
function positiveInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null;
}

/**
 * The section's `previewSize` — the rows it renders before "View all ›".
 *
 * **Recorded finding.** EXPERIENCE makes `previewSize` "a section option on ALL
 * list-rendering sections, relationship AND asset", but the contract carries it
 * only inside `relationshipProfile`. There is no section-level field, so an asset
 * section has nowhere structural to put it. Read defensively from the open
 * `bindings` object as a second source; the schema needs a section-level
 * `previewSize` (or the builder needs to stop offering it on asset sections)
 * before the asset case is real. Not added here — the contract is read-only for
 * this story.
 */
export function previewSizeOf(section: ViewSectionDefinition, fallback: number): number {
  const authored =
    positiveInt(section.relationshipProfile?.previewSize) ??
    positiveInt(section.bindings?.previewSize) ??
    fallback;
  if (authored <= MAX_PAGE_SIZE) return authored;
  // The clamp moves NO legal definition: `parse_page_size` 400s above 100, so every
  // authored value this branch sees would already have killed the section it reserved
  // height for (the relationship half applies no cap of its own and sent `pageSize=500`
  // verbatim; the asset half capped the REQUEST but not the height, so a `previewSize:
  // 500` gallery reserved `ceil(500 / 2) × 200 + 67`px of placeholder for 25 tiles).
  reportOnce(
    `previewSize:${section.id}:${authored}`,
    '[EntityView] authored previewSize exceeds the route maximum — clamped, so neither the reserved height nor the request can 400',
    { sectionId: section.id, authored, applied: MAX_PAGE_SIZE, maxPageSize: MAX_PAGE_SIZE }
  );
  return MAX_PAGE_SIZE;
}

/**
 * Bound-field count for a metadata table / field group.
 *
 * **Only `bindings.fields` counts.** `bindings` is an open object in the contract
 * (`{type: object}`, no `additionalProperties: false`), so it legitimately carries
 * keys that are not fields — `namespace`, `previewSize`, `assetType`. Counting
 * `Object.keys(bindings)` therefore produced a height driven by unrelated keys:
 * `bindings: {namespace: 'core'}` reserved one 26px line instead of the intended
 * four, and preventing exactly that reflow is the only reason the estimate exists.
 * Anything that is not a `fields` array falls back to the renderer default.
 */
function boundFieldCount(section: ViewSectionDefinition, fallback: number): number {
  const fields = section.bindings?.fields;
  return Array.isArray(fields) && fields.length > 0 ? fields.length : fallback;
}

/** Ancestry chain length for a hierarchy-cards section's relationship type. */
function ancestryChainLength(
  section: ViewSectionDefinition,
  summary: ContextSummary | undefined,
  fallback: number
): number {
  const relationshipType = section.relationshipProfile?.relationshipType;
  if (!relationshipType || !summary) return fallback;
  const chain = summary.ancestry.find((entry) => entry.relationshipType === relationshipType);
  // A real zero is a real zero for a COUNT, but a zero-height skeleton would let
  // the page reflow on arrival, which is the one thing the estimate exists to
  // prevent — so the height falls back rather than collapsing.
  return chain && chain.chain.length > 0 ? chain.chain.length : fallback;
}

/**
 * The narrow-tier column count a grid-mode spec divides by, reported once if a grid-mode
 * row shipped without a {@link SkeletonGrid}.
 *
 * The whole purpose of this table is preventing a rendered grid from drifting away from
 * its reserved height, so an unregistered grid must be LOUD rather than silently
 * degrading: `1` reproduces the old items arithmetic (an over-reservation, the safe sign)
 * and the warning names the component so the missing registration is findable.
 */
function narrowColumnsOf(section: ViewSectionDefinition, spec: SkeletonSpec): number {
  const columns = spec.grid?.narrowColumns;
  if (columns !== undefined && columns > 0) return columns;
  reportOnce(
    `unregisteredGrid:${section.component}`,
    '[EntityView] a grid-mode skeleton row declares no SkeletonGrid — reserving one item per row',
    { sectionId: section.id, component: section.component, registered: Object.keys(SKELETON_GRIDS) }
  );
  return 1;
}

/**
 * The item block only — `itemCount × height`, or the wrapped grid rows, with NO chrome.
 *
 * This is what a mounted component's own pending placeholder must reserve, and it exists
 * so that no component has to reach into `SkeletonSpec.chrome` to work it out. Story
 * 1.14's `AssetPending` drew a `Skeleton` at the FULL {@link sectionSkeletonHeight} while
 * the component rendered the real count line and chip row ABOVE it, so the chrome addend
 * was on screen twice: a default gallery reserved 267px as a lazy placeholder, occupied
 * 321px while mounted-pending and 254px loaded — two shifts on one lazy arrival, which is
 * the reserved ≠ rendered defect produced by mis-applying its own fix.
 *
 * A static row has no items, so its item block IS its height.
 */
export function sectionSkeletonItemsHeight(
  section: ViewSectionDefinition,
  summary?: ContextSummary
): number {
  const spec = sectionSkeletonSpec(section);
  if (spec.mode === 'static') return spec.height;

  const fallback = spec.defaultItemCount ?? 1;
  let itemCount = fallback;
  if (spec.itemSource === 'previewSize') itemCount = previewSizeOf(section, fallback);
  else if (spec.itemSource === 'boundFields') itemCount = boundFieldCount(section, fallback);
  else if (spec.itemSource === 'ancestryChain') {
    itemCount = ancestryChainLength(section, summary, fallback);
  }

  if (spec.mode === 'grid') {
    // ROWS, not items — and rows at the NARROW tier, which is the most the grid can wrap
    // to. Dividing by the design-width column count is true at exactly one breakpoint and
    // UNDER-reserves below it, which is the sign that moves the page.
    return Math.ceil(itemCount / narrowColumnsOf(section, spec)) * spec.height;
  }

  return itemCount * spec.height;
}

/**
 * The px height a section's skeleton reserves — the item block plus the component's chrome.
 *
 * @param summary - the context summary, when it has landed. Only
 *   `hierarchy-cards` reads it; every other row is definition-derived, so a
 *   skeleton renders at the right height before the summary arrives.
 */
export function sectionSkeletonHeight(
  section: ViewSectionDefinition,
  summary?: ContextSummary
): number {
  // `chrome` defaults to 0, so this is a no-op for every component that has not
  // measured its non-item chrome — no existing reserved height moves.
  const chrome = sectionSkeletonSpec(section).chrome ?? 0;
  return sectionSkeletonItemsHeight(section, summary) + chrome;
}

/**
 * The LITERAL Tailwind grid class a grid-mode section renders with.
 *
 * Resolved from the section's own {@link SkeletonSpec} → its {@link SkeletonGrid}, so the
 * columns the grid paints and the columns the placeholder divided by are the same
 * declaration by construction — which is the whole contract between this module and a
 * grid renderer.
 *
 * A section whose spec is not a grid falls back to
 * {@link SKELETON_GRID_BASE_CLASS} (two columns — see its doc for why not one). A
 * grid-mode spec with no {@link SkeletonGrid} takes the same fallback and is reported
 * once by {@link sectionSkeletonItemsHeight}'s reader.
 */
export function sectionGridClass(section: ViewSectionDefinition): string {
  const spec = sectionSkeletonSpec(section);
  if (spec.mode !== 'grid') return SKELETON_GRID_BASE_CLASS;
  return spec.grid?.className ?? SKELETON_GRID_BASE_CLASS;
}

// The payload estimate

/**
 * The item count the PAYLOAD estimate uses for a section.
 *
 * Deliberately not `sectionSkeletonItemsHeight`'s count, for two reasons that are
 * facts about renderers rather than duplication:
 *
 * - `timeline` is `mode: 'static'` (one reserved block whatever it plots) but its
 *   bytes are per marker, capped at {@link TIMELINE_MARKER_CAP};
 * - a grid's HEIGHT divides by columns because cards reflow. Bytes do not reflow, so
 *   the estimate multiplies the full item count.
 *
 * `hierarchy-cards` counts as its `defaultItemCount`: its real length comes from the
 * resolved `summary.ancestry`, which the builder does not hold for a draft, and the
 * chain is server-capped at 5 hops — so the default is both the honest estimate and
 * the ceiling's right order of magnitude.
 */
export function payloadItemCount(section: ViewSectionDefinition): number {
  const spec = sectionSkeletonSpec(section);
  if (spec.itemWeight === undefined) return 0;
  const fallback = spec.defaultItemCount ?? 0;
  if (section.component === 'timeline') {
    return Math.min(boundFieldCount(section, fallback), TIMELINE_MARKER_CAP);
  }
  if (spec.itemSource === 'boundFields') return boundFieldCount(section, fallback);
  if (spec.itemSource === 'previewSize') return previewSizeOf(section, fallback);
  return fallback;
}

/**
 * One section's estimated payload in BYTES: `itemCount × itemWeight + staticWeight`.
 *
 * Visibility is the CALLER's filter — {@link definitionPayloadBytes] applies it — because
 * the builder also wants a per-section number for a section it is about to unhide.
 */
export function sectionPayloadBytes(section: ViewSectionDefinition): number {
  const spec = sectionSkeletonSpec(section);
  const items = payloadItemCount(section);
  return items * (spec.itemWeight ?? 0) + spec.staticWeight;
}

/**
 * The whole composition's estimated payload, over VISIBLE sections only.
 *
 * A hidden section costs the reader nothing, exactly as it costs nothing against the
 * section budget — the two counts are filtered the same way for the same reason.
 */
export function definitionPayloadBytes(sections: readonly ViewSectionDefinition[]): number {
  return sections
    .filter((section) => section.visible !== false)
    .reduce((total, section) => total + sectionPayloadBytes(section), 0);
}
