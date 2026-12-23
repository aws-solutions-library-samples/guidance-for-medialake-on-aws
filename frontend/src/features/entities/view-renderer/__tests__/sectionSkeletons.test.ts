/**
 * The per-renderer skeleton table.
 *
 * The first block is a conformance gate in the shape of the registry conformance gate:
 * every one of the 12 component keys has a height, and no entry outlives its key.
 * Both directions, because a one-directional subset check would pass a table that
 * quietly grew a row the registry does not admit.
 *
 * The rest transcribes `EXPERIENCE.md`'s heights column so a drift is a failing
 * assertion rather than a subtly wrong skeleton, including the two rows the source
 * table does not carry (`hierarchy-cards`, `graph-launcher` height) — decided in
 * `sectionSkeletons.ts` and pinned here so the builder's payload estimator cannot
 * pick different numbers.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

import { COMPONENT_KEYS } from '../registry';
import { DEFAULT_SECTION_DENSITY, densityOf } from '../assets/assetSectionModel';
import {
  ASSET_GALLERY_CHROME,
  ASSET_TABLE_CHROME,
  ASSET_TABLE_ROW_HEIGHT,
  MAX_PAGE_SIZE,
  RELATIONSHIP_CARDS_SKELETON,
  RELATIONSHIP_CHIPS_SKELETON,
  RELATIONSHIP_TILES_SKELETON,
  RELATIONSHIP_LIST_CHROME,
  RELATIONSHIP_TABLE_CHROME,
  RELATIONSHIP_TABLE_ROW_HEIGHT,
  PAYLOAD_WARNING_BYTES,
  SECTION_SKELETONS,
  SKELETON_GRIDS,
  SKELETON_GRID_BASE_CLASS,
  definitionPayloadBytes,
  payloadItemCount,
  previewSizeOf,
  sectionPayloadBytes,
  resetSectionSkeletonWarnings,
  sectionGridClass,
  sectionSkeletonHeight,
  sectionSkeletonItemsHeight,
  sectionSkeletonSpec,
} from '../sectionSkeletons';
import type { SkeletonGrid } from '../sectionSkeletons';
import type { ContextSummary } from '../../api';
import type { ViewSectionDefinition } from '../types';

function section(
  component: string,
  overrides: Partial<ViewSectionDefinition> = {}
): ViewSectionDefinition {
  return { id: `sec-${component}`, component, ...overrides };
}

function summary(ancestry: ContextSummary['ancestry'] = []): ContextSummary {
  return {
    entityId: 'ent-1',
    entityType: 'episode',
    view: { entityType: 'episode', scope: 'tenant', version: 1, rung: 'tenant' },
    counts: { relationships: [], assets: { total: 0, byType: [] } },
    ancestry,
    actions: {},
  };
}

const warnings = () => mockLogger.warn.mock.calls.map(([message]) => String(message));

beforeEach(() => {
  vi.clearAllMocks();
  resetSectionSkeletonWarnings();
});

describe('skeleton table conformance', () => {
  it('every registry key has a skeleton entry', () => {
    const missing = COMPONENT_KEYS.filter((key) => !(key in SECTION_SKELETONS));
    expect(missing).toEqual([]);
  });

  it('no skeleton entry is absent from the registry (no extra keys)', () => {
    const extra = Object.keys(SECTION_SKELETONS).filter(
      (key) => !COMPONENT_KEYS.includes(key as (typeof COMPONENT_KEYS)[number])
    );
    expect(extra).toEqual([]);
  });

  it('the key sets are equal', () => {
    expect(Object.keys(SECTION_SKELETONS).sort()).toEqual([...COMPONENT_KEYS].sort());
  });

  it('every entry resolves to a positive height for a bare section', () => {
    for (const key of COMPONENT_KEYS) {
      expect(sectionSkeletonHeight(section(key)), key).toBeGreaterThan(0);
    }
  });

  /** Proven against the same comparison the rows above use, so it cannot drift. */
  it('the comparison detects a missing entry', () => {
    const withoutOne = Object.keys(SECTION_SKELETONS)
      .filter((key) => key !== COMPONENT_KEYS[0])
      .sort();
    expect(withoutOne).not.toEqual([...COMPONENT_KEYS].sort());
  });
});

describe('per-item heights × itemCount, plus the component chrome', () => {
  it.each([
    ['relationship-table', 6, 39, 70],
    ['asset-table', 6, 35, 94],
    ['relationship-list', 8, 44, 43],
  ])('%s: default previewSize %i × %ipx + %ipx', (component, defaultCount, rowHeight, chrome) => {
    expect(sectionSkeletonHeight(section(component))).toBe(defaultCount * rowHeight + chrome);
  });

  it('previewSize from the definition changes the height', () => {
    const tall = section('relationship-table', {
      relationshipProfile: { relationshipType: 'appearsIn', previewSize: 12 },
    });
    expect(sectionSkeletonHeight(tall)).toBe(12 * 39 + 70);
  });

  /**
   * The one renderer-dependent row in the table: `relationship-list` is 44px per
   * list row, but uses a representative 190px content-sized card estimate when
   * its profile renders cards. Both draw the same count line and footer.
   */
  it('relationship-list rendered as chips takes the chips skeleton', () => {
    const chips = section('relationship-list', {
      relationshipProfile: { relationshipType: 'about-topic', renderer: 'chips' },
    });
    expect(sectionSkeletonSpec(chips)).toBe(RELATIONSHIP_CHIPS_SKELETON);
    expect(sectionGridClass(chips)).toBe(SKELETON_GRIDS.relationshipChips.className);
  });

  it.each(['cards', 'map-linked-cards'] as const)(
    'relationship-list with the %s renderer uses the 190px card estimate, wrapped into NARROW-tier grid rows',
    (renderer) => {
      const cards = section('relationship-list', {
        relationshipProfile: { relationshipType: 'filmedAt', renderer },
      });
      expect(sectionSkeletonSpec(cards)).toBe(RELATIONSHIP_CARDS_SKELETON);
      // 6 cards over the NARROW 2 columns is three rendered rows, not six.
      expect(sectionSkeletonHeight(cards)).toBe(3 * 190 + 43);
      // The number it reserved before `mode: 'grid'`, so that correction cannot revert.
      expect(sectionSkeletonHeight(cards)).not.toBe(6 * 190 + 43);
      // And the number the design system-WIDTH column count would give. Dividing by the wide
      // tier is true at exactly one breakpoint and UNDER-reserves below it, which is the
      // sign that moves every anchor beneath the section.
      expect(sectionSkeletonHeight(cards)).not.toBe(2 * 190 + 43);
    }
  );

  it('relationship-list with the list renderer stays on the 44px row height', () => {
    const list = section('relationship-list', {
      relationshipProfile: { relationshipType: 'filmedAt', renderer: 'list' },
    });
    expect(sectionSkeletonHeight(list)).toBe(8 * 44 + 43);
  });

  it('metadata-table and field-group multiply the bound-field count by 26px', () => {
    const bound = { bindings: { fields: ['name', 'born', 'died'] } };
    expect(sectionSkeletonHeight(section('metadata-table', bound))).toBe(3 * 26);
    expect(sectionSkeletonHeight(section('field-group', bound))).toBe(3 * 26);
  });

  /**
   * `bindings` is an OPEN object in the contract, so it legitimately carries keys
   * that are not fields (`namespace`, `previewSize`, `assetType`). Counting
   * `Object.keys(bindings)` made the reserved height a function of unrelated keys —
   * `{namespace: 'core'}` reserved one 26px line instead of four — and preventing
   * exactly that reflow is the only reason the estimate exists.
   */
  it.each([
    ['a non-fields binding key', { namespace: 'core' }],
    ['several non-fields binding keys', { namespace: 'core', previewSize: 9, assetType: 'image' }],
    ['a fields value that is not an array', { fields: 'name' }],
    ['an empty fields array', { fields: [] }],
    ['an empty bindings object', {}],
  ])('falls back to the 4-line default for %s', (_label, bindings) => {
    expect(sectionSkeletonHeight(section('metadata-table', { bindings }))).toBe(4 * 26);
    expect(sectionSkeletonHeight(section('field-group', { bindings }))).toBe(4 * 26);
  });

  /**
   * Hole #1 in `EXPERIENCE.md`: no `hierarchy-cards` row at all. Decided as 90px
   * per card from the design system anatomy (44×58 poster thumb + label/title/sub), with
   * itemCount from the summary's already-depth-capped ancestry chain.
   *
   * **The third GRID, converted in a later fix.** `HierarchyCardsSection` paints
   * `grid grid-cols-2 @min-[640px]:grid-cols-3`, so the chain WRAPS and `mode: 'items'` reserved one
   * 90px row per ancestor — 270px for the three-card fallback that renders as two rows at
   * the narrow tier and one at the design width. These two rows previously pinned
   * `2 × 90` and `3 × 90`, i.e. they pinned the over-reservation; they now pin the wrapped
   * arithmetic, which is a different number for the same definition and therefore a real
   * behaviour change rather than a relaxed assertion.
   */
  it('hierarchy-cards wraps the ancestry chain into narrow-tier grid rows of 90px', () => {
    const cards = section('hierarchy-cards', {
      relationshipProfile: { relationshipType: 'partOf' },
    });
    const withChain = summary([
      {
        relationshipType: 'partOf',
        truncated: false,
        chain: [
          { entityId: 's1', title: 'Season 1', entityTypeId: 'season', tombstone: false },
          { entityId: 'sh1', title: 'The Show', entityTypeId: 'show', tombstone: false },
        ],
      },
    ]);
    // Two cards over two narrow columns is ONE row.
    expect(sectionSkeletonHeight(cards, withChain)).toBe(1 * 90);
    // The number `mode: 'items'` reserved, so the conversion cannot silently revert.
    expect(sectionSkeletonHeight(cards, withChain)).not.toBe(2 * 90);
  });

  it('hierarchy-cards falls back to 3 cards when the summary has not landed, wrapped', () => {
    const cards = section('hierarchy-cards', {
      relationshipProfile: { relationshipType: 'partOf' },
    });
    // Three cards over two narrow columns is TWO rows — not the three `mode: 'items'` gave.
    expect(sectionSkeletonHeight(cards)).toBe(2 * 90);
    expect(sectionSkeletonHeight(cards)).not.toBe(3 * 90);
    // …and not the ONE row the design-width column count would have reserved.
    expect(sectionSkeletonHeight(cards)).not.toBe(1 * 90);
  });
});

/**
 * The reserved height, composed from the class literals the components author.
 *
 * jsdom resolves no heights at all — no `calc()`, no line boxes, no borders — so
 * these are PINNED VALUES, not measurements.
 * One literal per rendered piece, declared once here, so a piece that changes in a
 * component has exactly one number to change here and a piece that is forgotten in
 * the model shows up as an arithmetic mismatch rather than as a silent 124px reflow.
 */
describe('the relationship heights equal the sum of the pieces the components render', () => {
  /** `py-1.5` / `pt-1.5` — 0.375rem at the default 16px root. */
  const PY_1_5 = 6;
  /** `mt-2` — 0.5rem. */
  const MT_2 = 8;
  /** `border-b` / `border-t`. */
  const BORDER = 1;
  /** `text-micro-1` line-height — 0.875rem. */
  const MICRO_1 = 14;
  /** `text-micro-2` line-height — 0.75rem. */
  const MICRO_2 = 12;

  /** `RelationshipCount` — one micro-1 line. */
  const COUNT_LINE = MICRO_1;
  /** `RelationshipFooter` — `mt-2 border-t pt-1.5` around one micro-1 line. */
  const FOOTER = MT_2 + BORDER + PY_1_5 + MICRO_1;
  /** `RelationshipTableSection`'s `<thead>` — `HEAD_CELL` + the row's `border-b`. */
  const THEAD = PY_1_5 * 2 + MICRO_1 + BORDER;
  /** One table row — `py-1.5` around a TWO-line provenance cell, plus `border-b`. */
  const TABLE_ROW = PY_1_5 * 2 + MICRO_1 + MICRO_2 + BORDER;

  it('the declared table row height is what the row composes to', () => {
    expect(RELATIONSHIP_TABLE_ROW_HEIGHT).toBe(TABLE_ROW);
    // The number it USED to declare, so the correction cannot silently revert.
    expect(RELATIONSHIP_TABLE_ROW_HEIGHT).not.toBe(36);
  });

  it('the list chrome addend is the count line plus the footer', () => {
    expect(RELATIONSHIP_LIST_CHROME).toBe(COUNT_LINE + FOOTER);
  });

  it('the table chrome addend adds the thead to the list chrome', () => {
    expect(RELATIONSHIP_TABLE_CHROME).toBe(COUNT_LINE + THEAD + FOOTER);
  });

  it('a default table reserves six composed rows plus the count line, thead and footer', () => {
    expect(sectionSkeletonHeight(section('relationship-table'))).toBe(
      6 * TABLE_ROW + COUNT_LINE + THEAD + FOOTER
    );
  });

  it('a default list reserves eight rows plus the count line and footer, and no thead', () => {
    expect(sectionSkeletonHeight(section('relationship-list'))).toBe(8 * 44 + COUNT_LINE + FOOTER);
  });

  /**
   * The addend defaults to 0 on purpose: this change must not move a single
   * component whose chrome nobody has measured. Asserted against the two shapes
   * the layout module owns and one static row.
   */
  it.each([
    ['metadata-table', 4 * 26],
    ['field-group', 4 * 26],
    ['sequence-strip', 90],
    ['help-block', 90],
  ])('%s reserves %ipx — no chrome addend, unchanged', (component, height) => {
    expect(SECTION_SKELETONS[component as keyof typeof SECTION_SKELETONS].chrome).toBeUndefined();
    expect(sectionSkeletonHeight(section(component))).toBe(height);
  });
});

/**
 * The ASSET heights, composed the same way — one literal per rendered
 * piece, pinned by VALUE because jsdom resolves none of them.
 */
describe('the asset heights equal the sum of the pieces the components render', () => {
  /** `py-1.5` — 0.375rem at the default 16px root. */
  const PY_1_5 = 6;
  /** `py-1` — 0.25rem. */
  const PY_1 = 4;
  /** `py-0.5` — 0.125rem. */
  const PY_0_5 = 2;
  /** `mt-2` — 0.5rem. */
  const MT_2 = 8;
  /** `border-b` / `border-t` / one chip border edge. */
  const BORDER = 1;
  /** `text-micro-1` line-height — 0.875rem. */
  const MICRO_1 = 14;
  /** `text-xs` line-height — `calc(1 / .75)` × 0.75rem. */
  const TEXT_XS = 16;

  /** One inert `Chip size="sm"` — `py-0.5` around a text-xs line, plus both borders. */
  const CHIP_SM = PY_0_5 * 2 + TEXT_XS + BORDER * 2;
  /** `AssetCount` — one micro-1 line. */
  const COUNT_LINE = MICRO_1;
  /** `AssetFilterChips` — `py-1` around a micro-1 label, plus both chip borders. */
  const CHIP_ROW = PY_1 * 2 + MICRO_1 + BORDER * 2;
  /** `AssetFooter` — `mt-2 border-t pt-1.5` around one micro-1 line. */
  const FOOTER = MT_2 + BORDER + PY_1_5 + MICRO_1;
  /** The asset table's `<thead>` — `py-1.5` around a micro-1 line, plus `border-b`. */
  const THEAD = PY_1_5 * 2 + MICRO_1 + BORDER;
  /** One asset table row — `py-1.5` around the ROLE CHIP (the tallest cell) + `border-b`. */
  const TABLE_ROW = PY_1_5 * 2 + CHIP_SM + BORDER;

  it('the declared asset table row height is what the row composes to', () => {
    expect(ASSET_TABLE_ROW_HEIGHT).toBe(TABLE_ROW);
    // The number it USED to declare, so the correction cannot silently revert.
    expect(ASSET_TABLE_ROW_HEIGHT).not.toBe(36);
    // The role chip, not the text, is what sets the height — a row modelled on a
    // micro-1 line alone would be 8px short.
    expect(CHIP_SM).toBeGreaterThan(MICRO_1);
  });

  it('the gallery chrome addend is the count line, the chip row and the footer', () => {
    expect(ASSET_GALLERY_CHROME).toBe(COUNT_LINE + CHIP_ROW + FOOTER);
  });

  it('the table chrome addend adds the thead to the gallery chrome', () => {
    expect(ASSET_TABLE_CHROME).toBe(COUNT_LINE + CHIP_ROW + THEAD + FOOTER);
  });

  it('a default asset table reserves six composed rows plus its chrome', () => {
    expect(sectionSkeletonHeight(section('asset-table'))).toBe(
      6 * TABLE_ROW + COUNT_LINE + CHIP_ROW + THEAD + FOOTER
    );
  });

  /**
   * The grid correction, stated as the thing that was wrong twice over: four tiles in the
   * gallery grid are TWO rows at the narrow tier and one at the design width, and
   * `mode: 'items'` reserved four of them — 800px of placeholder for a ~200–400px grid.
   */
  it('a default asset gallery reserves its narrow-tier grid rows plus its chrome', () => {
    expect(sectionSkeletonHeight(section('asset-gallery'))).toBe(
      2 * 200 + COUNT_LINE + CHIP_ROW + FOOTER
    );
    // What `mode: 'items'` reserved.
    expect(sectionSkeletonHeight(section('asset-gallery'))).not.toBe(
      4 * 200 + COUNT_LINE + CHIP_ROW + FOOTER
    );
    // …and what dividing by the design system-WIDTH column count reserved: one row against the two
    // the grid actually wraps to below `sm`. That is an UNDER-reservation, which is the
    // direction that moves the page rather than settling inside the section.
    expect(sectionSkeletonHeight(section('asset-gallery'))).not.toBe(
      1 * 200 + COUNT_LINE + CHIP_ROW + FOOTER
    );
  });

  it('a grid wraps: 9 tiles over the narrow 2 columns reserve 5 rows, not 9 and not 3', () => {
    const wide = section('asset-gallery', { bindings: { previewSize: 9 } });
    expect(sectionSkeletonHeight(wide)).toBe(5 * 200 + ASSET_GALLERY_CHROME);
    expect(sectionSkeletonHeight(wide)).not.toBe(9 * 200 + ASSET_GALLERY_CHROME);
    expect(sectionSkeletonHeight(wide)).not.toBe(3 * 200 + ASSET_GALLERY_CHROME);
  });

  /**
   * The whole contract between this module and a grid renderer, and the reason a
   * {@link SkeletonGrid} is ONE object: the class the grid paints and the column counts the
   * estimate divides by cannot be changed independently, because they are the same
   * declaration. The class has to be a literal because Tailwind has no safelist here.
   *
   * Every tier is checked against the class TEXT, so a `narrowColumns` that disagrees with
   * the `grid-cols-N` it ships beside is a failure rather than a silent 2-vs-4 divergence.
   */
  it.each(Object.entries(SKELETON_GRIDS) as Array<[string, SkeletonGrid]>)(
    'the %s grid declares a class that names every one of its own column counts',
    (_name, grid) => {
      expect(grid.className).toContain(`grid-cols-${grid.narrowColumns}`);
      expect(grid.className).toContain(`@min-[640px]:grid-cols-${grid.wideColumns}`);
      // The narrow tier is the unprefixed one, so it is the count that applies below `sm`.
      expect(grid.className.startsWith(`grid-cols-${grid.narrowColumns} `)).toBe(true);
      if (grid.maxColumns !== undefined) {
        // A card grid steps past the `sm` tier so cards stop inflating with the container;
        // the widest count is declared rather than hidden in the literal.
        expect(grid.className).toContain(`grid-cols-${grid.maxColumns}`);
        expect(grid.maxColumns).toBeGreaterThan(grid.wideColumns);
      }
    }
  );

  /**
   * Column counts may only ever INCREASE across the tiers. A tier that stepped back down
   * would make cards grow on a wider screen — the defect this stepping exists to fix — and
   * would also break the estimate's guarantee that the narrow tier is the most rows.
   */
  it.each(Object.entries(SKELETON_GRIDS) as Array<[string, SkeletonGrid]>)(
    'the %s grid never steps DOWN in columns as the container widens',
    (_name, grid) => {
      const tiers = [...grid.className.matchAll(/grid-cols-(\d+)/g)].map((m) => Number(m[1]));
      expect(tiers.length).toBeGreaterThan(1);
      expect([...tiers].sort((a, b) => a - b)).toEqual(tiers);
    }
  );

  it.each([
    ['asset-gallery', SKELETON_GRIDS.assetGallery],
    ['relationship-list', SKELETON_GRIDS.relationshipCards],
    ['hierarchy-cards', SKELETON_GRIDS.hierarchyCards],
  ])('%s paints the grid class its own spec declares', (component, grid) => {
    const forComponent =
      component === 'relationship-list'
        ? section('relationship-list', {
            relationshipProfile: { relationshipType: 'filmedAt', renderer: 'cards' },
          })
        : section(component, { relationshipProfile: { relationshipType: 'partOf' } });
    expect(sectionSkeletonSpec(forComponent).grid).toBe(grid);
    expect(sectionGridClass(forComponent)).toBe(grid.className);
  });

  /**
   * The three grid renderers are the three grid specs — both directions, so a fourth grid
   * cannot arrive with a hardcoded class (which is what `hierarchy-cards` was) and a
   * registration cannot outlive its renderer.
   */
  it('every grid-mode spec carries a registered SkeletonGrid, and every registration is used', () => {
    const gridSpecs = Object.entries(SECTION_SKELETONS)
      .filter(([, spec]) => spec.mode === 'grid')
      .map(([key]) => key);
    expect(gridSpecs.sort()).toEqual(['asset-gallery', 'hierarchy-cards']);
    expect(RELATIONSHIP_CARDS_SKELETON.mode).toBe('grid');
    expect(RELATIONSHIP_CHIPS_SKELETON.mode).toBe('grid');

    const declared = [
      ...Object.values(SECTION_SKELETONS).map((spec) => spec.grid),
      RELATIONSHIP_CARDS_SKELETON.grid,
      RELATIONSHIP_CHIPS_SKELETON.grid,
      RELATIONSHIP_TILES_SKELETON.grid,
    ].filter((grid) => grid !== undefined);
    const registered = Object.values(SKELETON_GRIDS);
    for (const grid of registered) expect(declared).toContain(grid);
    for (const grid of declared) expect(registered).toContain(grid);
  });

  /**
   * The fallback's doc used to call this "the single-column base" while the code returned
   * `grid-cols-2`. The CODE was right — a bare `grid` with no `grid-cols-*` renders one
   * column, which is the shape nothing here wants, and both registered grids' narrow tier is
   * two — so the doc is what changed, and the constant is now named.
   */
  it('a non-grid section gets the named two-column base rather than an undefined class', () => {
    expect(sectionGridClass(section('asset-table'))).toBe(SKELETON_GRID_BASE_CLASS);
    expect(SKELETON_GRID_BASE_CLASS).toBe('grid-cols-2');
  });
});

describe('static heights', () => {
  it.each([
    ['timeline', 120],
    ['map', 300],
    ['sequence-strip', 90],
    ['help-block', 90],
    // Hole #2 in EXPERIENCE.md: 5KB under "other static components", no height.
    // Decided as 90px — a one-line invitation strip, same shape as the sequence
    // strip and the help block.
    ['graph-launcher', 90],
  ])('%s is %ipx static', (component, height) => {
    expect(sectionSkeletonHeight(section(component))).toBe(height);
  });

  it('a static height ignores previewSize', () => {
    const withPreview = section('map', {
      relationshipProfile: { relationshipType: 'locatedAt', previewSize: 20 },
    });
    expect(sectionSkeletonHeight(withPreview)).toBe(300);
  });
});

describe('previewSizeOf', () => {
  it('prefers the relationship profile, then bindings, then the renderer default', () => {
    expect(
      previewSizeOf(
        section('relationship-table', {
          relationshipProfile: { relationshipType: 'x', previewSize: 3 },
          bindings: { previewSize: 9 },
        }),
        6
      )
    ).toBe(3);
    expect(previewSizeOf(section('asset-gallery', { bindings: { previewSize: 9 } }), 4)).toBe(9);
    expect(previewSizeOf(section('asset-gallery'), 4)).toBe(4);
  });

  it('rejects non-positive and non-integer values rather than trusting the wire', () => {
    expect(previewSizeOf(section('asset-gallery', { bindings: { previewSize: 0 } }), 4)).toBe(4);
    expect(previewSizeOf(section('asset-gallery', { bindings: { previewSize: -2 } }), 4)).toBe(4);
    expect(previewSizeOf(section('asset-gallery', { bindings: { previewSize: 2.5 } }), 4)).toBe(4);
    expect(previewSizeOf(section('asset-gallery', { bindings: { previewSize: '8' } }), 4)).toBe(4);
  });

  /**
   * The clamp that was deferred and later added.
   *
   * `parse_page_size` **400s above 100 and never clamps**, so every authored value above
   * `MAX_PAGE_SIZE` was already a dead section — the relationship half applied no cap of its
   * own and sent `pageSize=500` verbatim — while the reserved height was computed from the
   * uncapped number regardless. So the clamp moves NO legal definition, which is why it
   * belongs at the one reader rather than in a residual arguing it is risky.
   */
  it('clamps an authored previewSize at the route maximum, for the height as well as the request', () => {
    const huge = section('asset-gallery', { bindings: { previewSize: 500 } });
    expect(previewSizeOf(huge, 4)).toBe(MAX_PAGE_SIZE);
    expect(MAX_PAGE_SIZE).toBe(100);
    // The reserved height follows, because it reads the same function: `ceil(500 / 2) × 200`
    // was a 25,067px placeholder for at most 100 tiles' worth of grid.
    expect(sectionSkeletonHeight(huge)).toBe(50 * 200 + ASSET_GALLERY_CHROME);
    expect(sectionSkeletonHeight(huge)).not.toBe(250 * 200 + ASSET_GALLERY_CHROME);
  });

  it('clamps the RELATIONSHIP half too, which had no cap anywhere and 400ed its own section', () => {
    const huge = section('relationship-table', {
      relationshipProfile: { relationshipType: 'appearsIn', previewSize: 500 },
    });
    expect(previewSizeOf(huge, 6)).toBe(MAX_PAGE_SIZE);
    expect(sectionSkeletonHeight(huge)).toBe(100 * 39 + 70);
  });

  it('says nothing and changes nothing at or below the maximum', () => {
    expect(previewSizeOf(section('asset-gallery', { bindings: { previewSize: 100 } }), 4)).toBe(
      100
    );
    expect(previewSizeOf(section('asset-gallery', { bindings: { previewSize: 99 } }), 4)).toBe(99);
    expect(warnings()).toHaveLength(0);
  });

  it('warns exactly once when the clamp bites, naming the authored and applied values', () => {
    const huge = section('asset-gallery', { bindings: { previewSize: 500 } });
    previewSizeOf(huge, 4);
    previewSizeOf(huge, 4);
    expect(
      warnings().filter((message) => message.includes('exceeds the route maximum'))
    ).toHaveLength(1);
    expect(mockLogger.warn).toHaveBeenCalledWith(
      expect.stringContaining('exceeds the route maximum'),
      expect.objectContaining({ sectionId: 'sec-asset-gallery', authored: 500, applied: 100 })
    );
  });
});

/**
 * The ITEM BLOCK, separately from the chrome.
 *
 * A mounted component that draws its own count line and chip row and THEN a placeholder at
 * the full reserved height paints the chrome addend twice. `sectionSkeletonItemsHeight` is
 * what its pending body reserves, and it is a function here rather than
 * `height - (spec.chrome ?? 0)` in a component so nobody has to reach into a `SkeletonSpec`
 * to find out what their own chrome was.
 */
describe('sectionSkeletonItemsHeight', () => {
  it.each([
    ['asset-gallery', 2 * 200, ASSET_GALLERY_CHROME],
    ['asset-table', 6 * 35, ASSET_TABLE_CHROME],
    ['relationship-table', 6 * 39, RELATIONSHIP_TABLE_CHROME],
    ['relationship-list', 8 * 44, RELATIONSHIP_LIST_CHROME],
  ])(
    '%s: the items are %ipx and the chrome %ipx, and the two compose',
    (component, items, chrome) => {
      expect(sectionSkeletonItemsHeight(section(component))).toBe(items);
      expect(sectionSkeletonHeight(section(component))).toBe(items + chrome);
      // The addend is real, so the two numbers are genuinely different — a component using
      // the wrong one is a visible defect, not a rounding difference.
      expect(sectionSkeletonItemsHeight(section(component))).not.toBe(
        sectionSkeletonHeight(section(component))
      );
    }
  );

  it.each([
    ['metadata-table', 4 * 26],
    ['field-group', 4 * 26],
  ])('%s has no chrome, so its item block IS its reserved height', (component, height) => {
    expect(sectionSkeletonItemsHeight(section(component))).toBe(height);
    expect(sectionSkeletonHeight(section(component))).toBe(height);
  });

  it.each([
    ['map', 300],
    ['sequence-strip', 90],
    ['graph-launcher', 90],
  ])('a static row has no items, so %s reports its own %ipx', (component, height) => {
    expect(sectionSkeletonItemsHeight(section(component))).toBe(height);
  });
});

/**
 * The mechanism has to be LOUD when it is bypassed, because preventing exactly that drift is
 * its entire purpose. A grid-mode row with no {@link SkeletonGrid} is now structurally
 * unusual rather than merely possible — the class travels with the column counts — but if one
 * ships, it reserves one item per row (the over-reserving, page-stable direction) and says so.
 */
describe('an unregistered grid', () => {
  it('reserves one item per row and warns once, rather than degrading silently', () => {
    const registered = SECTION_SKELETONS['asset-gallery'];
    // The rogue row a future grid could ship: `mode: 'grid'` with no registration.
    SECTION_SKELETONS['asset-gallery'] = { ...registered, grid: undefined };
    try {
      const gallery = section('asset-gallery');
      // Four tiles at one per row — the OLD `mode: 'items'` arithmetic, which over-reserves
      // and therefore cannot move the page while the mistake is being found.
      expect(sectionSkeletonItemsHeight(gallery)).toBe(4 * 200);
      sectionSkeletonItemsHeight(gallery);
      expect(
        warnings().filter((message) => message.includes('declares no SkeletonGrid'))
      ).toHaveLength(1);
      // …and it takes the named base class rather than rendering a single column.
      expect(sectionGridClass(gallery)).toBe(SKELETON_GRID_BASE_CLASS);
    } finally {
      SECTION_SKELETONS['asset-gallery'] = registered;
    }
  });
});

describe('an unknown component', () => {
  /** The degraded state still needs a height, or the page reflows around it. */
  it('gets a positive fallback height rather than zero', () => {
    expect(sectionSkeletonHeight(section('crystal-ball'))).toBe(90);
  });
});

// Payload weights — the table's other column

describe('payload weights conformance', () => {
  const KB = 1024;

  it('every registry key declares a staticWeight', () => {
    // Not optional, unlike `itemWeight`: every renderer costs something to ship,
    // and a missing number would silently estimate a section at zero bytes.
    for (const key of COMPONENT_KEYS) {
      const spec = SECTION_SKELETONS[key];
      expect(spec.staticWeight, key).toBeGreaterThan(0);
    }
  });

  it('transcribes the UX weight column', () => {
    // The source table by renderer. Heights live in the block above; these are bytes,
    // and the two are asserted separately because they share only `itemCount`.
    expect(SECTION_SKELETONS['metadata-table'].itemWeight).toBe(0.5 * KB);
    expect(SECTION_SKELETONS['field-group'].itemWeight).toBe(0.5 * KB);
    expect(SECTION_SKELETONS['asset-table'].itemWeight).toBe(2 * KB);
    expect(SECTION_SKELETONS['relationship-table'].itemWeight).toBe(2 * KB);
    expect(SECTION_SKELETONS['relationship-list'].itemWeight).toBe(3 * KB);
    expect(RELATIONSHIP_CARDS_SKELETON.itemWeight).toBe(15 * KB);
    expect(SECTION_SKELETONS['hierarchy-cards'].itemWeight).toBe(15 * KB);
    expect(SECTION_SKELETONS['asset-gallery'].itemWeight).toBe(40 * KB);
    expect(SECTION_SKELETONS.timeline.itemWeight).toBe(1 * KB);
    expect(SECTION_SKELETONS.map.staticWeight).toBe(250 * KB);
    for (const key of ['sequence-strip', 'graph-launcher', 'help-block'] as const) {
      expect(SECTION_SKELETONS[key].staticWeight, key).toBe(5 * KB);
      expect(SECTION_SKELETONS[key].itemWeight, key).toBeUndefined();
    }
  });

  it('the warning threshold is 1.5MB', () => {
    expect(PAYLOAD_WARNING_BYTES).toBe(1.5 * 1024 * 1024);
  });
});

describe('payloadItemCount', () => {
  it('reads previewSize for list-rendering sections', () => {
    const section = {
      id: 's',
      component: 'relationship-table',
      relationshipProfile: { relationshipType: 'r', previewSize: 9 },
    };
    expect(payloadItemCount(section)).toBe(9);
  });

  it('falls back to the renderer default when previewSize is absent', () => {
    expect(payloadItemCount({ id: 's', component: 'relationship-list' })).toBe(8);
  });

  it('counts bound fields for metadata renderers', () => {
    const section = { id: 's', component: 'field-group', bindings: { fields: ['a', 'b', 'c'] } };
    expect(payloadItemCount(section)).toBe(3);
  });

  it('caps the timeline at 20 markers even though its HEIGHT is static', () => {
    const fields = Array.from({ length: 40 }, (_, i) => `f${i}`);
    const section = { id: 's', component: 'timeline', bindings: { fields } };
    // The height row says `static` — the byte count does not, and that disagreement
    // is a property of the renderer rather than a gap in the table.
    expect(SECTION_SKELETONS.timeline.mode).toBe('static');
    expect(payloadItemCount(section)).toBe(20);
  });

  it('does NOT divide a grid by its columns — bytes do not reflow', () => {
    const section = {
      id: 's',
      component: 'asset-gallery',
      bindings: { previewSize: 8 },
    };
    // The HEIGHT wraps 8 tiles into 4 narrow-tier rows; the payload ships 8 cards.
    expect(payloadItemCount(section)).toBe(8);
  });

  it('is zero for a renderer with no per-item cost', () => {
    expect(payloadItemCount({ id: 's', component: 'map' })).toBe(0);
    expect(payloadItemCount({ id: 's', component: 'graph-launcher' })).toBe(0);
  });

  it('stays zero for a weightless spec that declares an item COUNT', () => {
    // No shipped weightless row carries `defaultItemCount`, so the row above cannot
    // tell "no per-item cost" from "no default count". This one can: the count exists
    // and the weight does not, and the answer is still zero items — a section with no
    // per-item byte cost ships no per-item bytes however many things it draws.
    // Patched in place with a restore, the way the unregistered-grid row does it.
    const registered = SECTION_SKELETONS['help-block'];
    SECTION_SKELETONS['help-block'] = { ...registered, defaultItemCount: 7 };
    try {
      expect(SECTION_SKELETONS['help-block'].itemWeight).toBeUndefined();
      expect(payloadItemCount({ id: 's', component: 'help-block' })).toBe(0);
      expect(sectionPayloadBytes({ id: 's', component: 'help-block' })).toBe(
        registered.staticWeight
      );
    } finally {
      SECTION_SKELETONS['help-block'] = registered;
    }
  });
});

describe('sectionPayloadBytes and definitionPayloadBytes', () => {
  const KB = 1024;

  it('is itemCount × itemWeight + staticWeight', () => {
    const section = {
      id: 's',
      component: 'relationship-table',
      relationshipProfile: { relationshipType: 'r', previewSize: 6 },
    };
    expect(sectionPayloadBytes(section)).toBe(6 * 2 * KB + 5 * KB);
  });

  it('charges a static renderer its static weight alone', () => {
    expect(sectionPayloadBytes({ id: 's', component: 'map' })).toBe(250 * KB);
  });

  it('sums the composition', () => {
    const sections = [
      { id: 'a', component: 'map' },
      { id: 'b', component: 'help-block' },
    ];
    expect(definitionPayloadBytes(sections)).toBe(250 * KB + 5 * KB);
  });

  it('EXCLUDES hidden sections, exactly as the section budget does', () => {
    const sections = [
      { id: 'a', component: 'map' },
      { id: 'b', component: 'map', visible: false },
    ];
    // A hidden section costs the reader nothing. If this ever counts, the readout
    // starts warning an author about weight they are not shipping.
    expect(definitionPayloadBytes(sections)).toBe(250 * KB);
  });

  it('counts a section whose visible flag is explicitly true', () => {
    const sections = [{ id: 'a', component: 'map', visible: true }];
    expect(definitionPayloadBytes(sections)).toBe(250 * KB);
  });

  it('a default Person-shaped composition lands well under the warning threshold', () => {
    // The positive control: the shipped reference composition must not open the
    // builder already warning, or the threshold means nothing.
    const sections = [
      { id: 'profile', component: 'metadata-table' },
      { id: 'bio', component: 'field-group', bindings: { fields: ['description'] } },
      {
        id: 'appearances',
        component: 'relationship-table',
        relationshipProfile: { relationshipType: 'hasParticipant', previewSize: 9 },
      },
      { id: 'timeline', component: 'timeline', bindings: { fields: ['birthDate'] } },
      { id: 'assets', component: 'asset-gallery' },
      { id: 'graph', component: 'graph-launcher' },
    ];
    expect(definitionPayloadBytes(sections)).toBeLessThan(PAYLOAD_WARNING_BYTES);
  });

  it('one map plus a large gallery crosses the threshold', () => {
    // The other side of the same claim: the threshold is reachable by authoring, not
    // only by a pathological section count.
    const sections = [
      { id: 'map', component: 'map' },
      { id: 'gallery', component: 'asset-gallery', bindings: { previewSize: 40 } },
    ];
    expect(definitionPayloadBytes(sections)).toBeGreaterThan(PAYLOAD_WARNING_BYTES);
  });
});

describe('the density preset has a reader', () => {
  /*
    Before this reader existed, `style.density` was a closed, validated enum that NOTHING
    consumed: the two card-driven relationship renderers passed a hardcoded `compact`, so an
    authored `comfortable` did nothing at all. That made the preset unofferable — an inspector
    control for it would have been a dead affordance — so the reader is what turns the
    contract's enum into a design-system preset an author can actually use.
  */
  it('reads an authored density', () => {
    expect(
      densityOf({ id: 's', component: 'relationship-list', style: { density: 'comfortable' } })
    ).toBe('comfortable');
    expect(
      densityOf({ id: 's', component: 'relationship-list', style: { density: 'compact' } })
    ).toBe('compact');
  });

  it('falls back to what shipped, not to the card default', () => {
    /*
      `compact` — the value both consumers hardcoded before this existed. The card config's own
      default is `comfortable`, so defaulting to "the card default" would silently restyle every
      existing relationship list on a definition that authors nothing.
    */
    expect(DEFAULT_SECTION_DENSITY).toBe('compact');
    expect(densityOf({ id: 's', component: 'relationship-list' })).toBe('compact');
    expect(densityOf({ id: 's', component: 'relationship-list', style: {} })).toBe('compact');
  });

  it('ignores a value outside the enum rather than passing it through', () => {
    // The contract closes the enum, but a stored document of any age reaches this reader —
    // and an unknown token reaching the card config would be an invalid prop, not a preset.
    expect(
      densityOf({
        id: 's',
        component: 'relationship-list',
        style: { density: 'spacious' as never },
      })
    ).toBe('compact');
  });
});

/**
 * UNIFORMITY across detail pages.
 *
 * Card size on a detail page is decided by the column ladder, so "do all entity detail pages
 * look the same" reduces to "do their grids share one declaration". They did not: related
 * assets stopped at four columns and grew with the page, and the ancestry grid stopped at
 * three while the relationship grid next to it went to eight — two different card sizes on
 * one page, from two hand-written class strings.
 */
describe('one ladder, every card grid', () => {
  const CARD_GRIDS = ['relationshipCards', 'hierarchyCards'] as const;
  const ALL_TILE_GRIDS = [...CARD_GRIDS, 'assetGallery'] as const;

  it('draws entity cards from the IDENTICAL class, not merely similar ones', () => {
    const [first, ...rest] = CARD_GRIDS.map((key) => SKELETON_GRIDS[key].className);

    for (const className of rest) expect(className).toBe(first);
  });

  it('escalates every tile grid to the same widest tier', () => {
    for (const key of ALL_TILE_GRIDS) {
      const grid = SKELETON_GRIDS[key];
      expect(grid.maxColumns).toBe(8);
      expect(grid.className).toContain('grid-cols-8');
    }
  });

  it('steps every tile grid at the same breakpoints above the sm tier', () => {
    // Below this, a 16:9 tile legitimately fits one column more than a square card; above it
    // they are the same, which is what stops related assets from ballooning.
    const SHARED = [
      '@min-[1200px]:grid-cols-5',
      '@min-[1600px]:grid-cols-6',
      '@min-[1900px]:grid-cols-7',
      '@min-[2200px]:grid-cols-8',
    ];

    for (const key of ALL_TILE_GRIDS) {
      for (const tier of SHARED) expect(SKELETON_GRIDS[key].className).toContain(tier);
    }
  });
});
