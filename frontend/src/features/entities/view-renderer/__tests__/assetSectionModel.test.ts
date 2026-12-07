/**
 * The asset sections' pure model.
 *
 * No DOM, no router, no provider — table-testable algebra only. The RENDERED half
 * (which request each chip issues, which state a reader sees, whether a tile is a real
 * anchor) lives in `assetSections.test.tsx`; putting a network claim here would make it
 * a claim about a fixture.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

import {
  ASSET_ASPECT_CLASSES,
  ASSET_GLYPHS,
  ASSET_PAGE_SIZE,
  ASSET_PREVIEW_DEFAULTS,
  ASSET_TYPE_CHIPS,
  ASSET_WIRE_TYPES,
  DEFAULT_ASSET_ASPECT,
  MAX_PAGE_SIZE,
  activeFilterParams,
  assetAspectClass,
  assetChipCount,
  assetKindOf,
  assetPageSize,
  assetPreviewSize,
  assetThumbnail,
  assetTitle,
  assetTypeGlyphKey,
  chipAssetType,
  entityHasNoAssets,
  initialAssetTypeChip,
  isAssetTombstone,
  isFilteredActive,
  resetAssetSectionWarnings,
  savedFilterChips,
  type AssetSavedFilterChip,
} from '../assets/assetSectionModel';
import { ASSET_TYPE_MAP } from '@/features/assets/utils/transformAsset';
import {
  SECTION_SKELETONS,
  previewSizeOf,
  resetSectionSkeletonWarnings,
} from '../sectionSkeletons';
import type { AssetSectionRow, ContextSummary } from '../../api';
import type { ViewSavedFilter, ViewSectionDefinition } from '../types';

function section(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return { id: 'assets', component: 'asset-gallery', ...overrides };
}

function summary(
  assets: ContextSummary['counts']['assets'] = { total: 0, byType: [] }
): ContextSummary {
  return {
    entityId: 'ent-1',
    entityType: 'location',
    view: { entityType: 'location', scope: 'tenant', version: 1, rung: 'tenant' },
    counts: { relationships: [], assets },
    ancestry: [],
    actions: {},
  };
}

function row(
  overrides: Partial<AssetSectionRow['display']> & { id?: string } = {}
): AssetSectionRow {
  const { id = 'rel-1', ...display } = overrides;
  return {
    relationshipId: id,
    assetId: 'ast-1',
    relationshipType: 'hasPhoto',
    display: {
      title: 'STAGE_A_WIDE',
      thumbnail: null,
      assetType: 'image',
      tombstone: false,
      ...display,
    },
    predicates: {},
    metadata: {},
    createdAt: '2026-01-02T00:00:00Z',
  };
}

const warnings = () => mockLogger.warn.mock.calls.map(([message]) => String(message));

beforeEach(() => {
  vi.clearAllMocks();
  resetAssetSectionWarnings();
  // `previewSizeOf`'s clamp has its own dedupe set, in the module that owns the bound.
  resetSectionSkeletonWarnings();
});

// The fixed chip row

describe('ASSET_TYPE_CHIPS', () => {
  it('is the AC row, in the AC order, with `all` carrying no wire type', () => {
    expect(ASSET_TYPE_CHIPS.map((chip) => chip.key)).toEqual([
      'all',
      'video',
      'audio',
      'image',
      'document',
    ]);
    expect(chipAssetType('all')).toBeNull();
    expect(ASSET_TYPE_CHIPS.filter((chip) => chip.assetType !== null)).toHaveLength(4);
  });

  it('each named chip carries its own wire value verbatim', () => {
    expect(chipAssetType('video')).toBe('video');
    expect(chipAssetType('audio')).toBe('audio');
    expect(chipAssetType('image')).toBe('image');
    expect(chipAssetType('document')).toBe('document');
  });
});

describe('assetChipCount', () => {
  /**
   * The load-bearing row. The wire vocabulary has NINE members and the chips name four,
   * so `all` must be `counts.assets.total` — and this fixture carries a `caption` bucket
   * plus a tombstone-shaped `""` bucket precisely so a SUMMING implementation produces a
   * different number and fails, rather than agreeing by coincidence.
   */
  it('`all` is the summary total, never a sum of the four visible chips', () => {
    const context = summary({
      total: 24,
      byType: [
        { assetType: 'image', count: 12 },
        { assetType: 'video', count: 4 },
        { assetType: 'caption', count: 5 },
        { assetType: '', count: 3 },
      ],
    });
    expect(assetChipCount('all', context)).toBe(24);
    const sumOfChips = ['video', 'audio', 'image', 'document']
      .map((type) => context.counts.assets.byType.find((r) => r.assetType === type)?.count ?? 0)
      .reduce((total, count) => total + count, 0);
    expect(sumOfChips).toBe(16);
    expect(assetChipCount('all', context)).not.toBe(sumOfChips);
  });

  it('a named type reads its own byType row', () => {
    const context = summary({ total: 24, byType: [{ assetType: 'image', count: 12 }] });
    expect(assetChipCount('image', context)).toBe(12);
  });

  it('a named type with no byType row is an honest ZERO, not countless', () => {
    const context = summary({ total: 24, byType: [{ assetType: 'image', count: 12 }] });
    expect(assetChipCount('audio', context)).toBe(0);
    expect(assetChipCount('audio', context)).not.toBeNull();
  });

  it('no summary is COUNTLESS — null, not zero', () => {
    expect(assetChipCount('all', undefined)).toBeNull();
    expect(assetChipCount('video', undefined)).toBeNull();
  });

  it('a non-finite wire count degrades to zero rather than rendering NaN', () => {
    const context = summary({
      total: Number.NaN,
      byType: [{ assetType: 'video', count: Number.NaN }],
    });
    expect(assetChipCount('all', context)).toBe(0);
    expect(assetChipCount('video', context)).toBe(0);
  });
});

// PreviewSize, pageSize, both caps

describe('previewSize and pageSize', () => {
  /**
   * Pinned AGAINST the skeleton table rather than restating 4 and 6: the reserved height
   * and the rendered tile count have to be the same number, and one function of one
   * constant is the only way to guarantee it.
   */
  it('the preview defaults ARE the skeleton table defaultItemCounts', () => {
    expect(ASSET_PREVIEW_DEFAULTS.gallery).toBe(
      SECTION_SKELETONS['asset-gallery'].defaultItemCount
    );
    expect(ASSET_PREVIEW_DEFAULTS.table).toBe(SECTION_SKELETONS['asset-table'].defaultItemCount);
    // And they are the AC's numbers.
    expect(ASSET_PREVIEW_DEFAULTS).toEqual({ gallery: 4, table: 6 });
  });

  it('restates the route bounds as named constants', () => {
    expect(MAX_PAGE_SIZE).toBe(100);
    expect(ASSET_PAGE_SIZE).toBe(25);
  });

  it('uses the per-kind default when nothing is authored', () => {
    expect(assetPreviewSize(section(), 'gallery')).toBe(4);
    expect(assetPreviewSize(section({ component: 'asset-table' }), 'table')).toBe(6);
    expect(assetPageSize(section())).toBe(25);
  });

  it('bindings.previewSize overrides the default', () => {
    expect(assetPreviewSize(section({ bindings: { previewSize: 8 } }), 'gallery')).toBe(8);
  });

  it('rejects a non-positive / non-integer bindings value rather than trusting the wire', () => {
    for (const previewSize of [0, -3, 2.5, '8', null]) {
      expect(assetPreviewSize(section({ bindings: { previewSize } }), 'gallery')).toBe(4);
    }
    for (const pageSize of [0, -3, 2.5, '40']) {
      expect(assetPageSize(section({ bindings: { pageSize } }))).toBe(25);
    }
  });

  it('caps previewSize at the section pageSize — the AC clause', () => {
    const capped = section({ bindings: { previewSize: 40, pageSize: 10 } });
    expect(assetPreviewSize(capped, 'gallery')).toBe(10);
  });

  /**
   * The cap that keeps a legal definition from killing its own section: the preview size
   * IS the request's `pageSize`, and `parse_page_size` raises a 400 above 100 rather than
   * clamping. Both the preview and the expanded page size are bounded.
   *
   * Since the fix pass, `previewSizeOf` clamps at the same bound too, so the RESERVED HEIGHT
   * is bounded as well — `assetPreviewSize` capped the request while the placeholder was
   * still computed from the raw authored number.
   */
  it('caps previewSize AND pageSize at the route maximum of 100', () => {
    const huge = section({ bindings: { previewSize: 500, pageSize: 500 } });
    expect(assetPreviewSize(huge, 'gallery')).toBe(100);
    expect(assetPageSize(huge)).toBe(100);
    expect(previewSizeOf(huge, ASSET_PREVIEW_DEFAULTS.gallery)).toBe(MAX_PAGE_SIZE);
  });

  /**
   * The authored value is now clamped by `previewSizeOf` BEFORE `assetPreviewSize` sees it,
   * so this row reports the clamped 100 rather than the raw 500 — and the author still gets
   * exactly one signal per bound that actually bit. Two distinct bounds, two distinct
   * messages, each deduped on its own key: the clamp (500 → 100, the route maximum) and the
   * cap (100 → 25, this section's own `pageSize`).
   */
  it('warns exactly once when a cap bites, naming the authored and applied values', () => {
    const capped = section({ bindings: { previewSize: 500 } });
    expect(assetPreviewSize(capped, 'gallery')).toBe(25);
    expect(assetPreviewSize(capped, 'gallery')).toBe(25);
    expect(warnings().filter((message) => message.includes('previewSize capped'))).toHaveLength(1);
    expect(mockLogger.warn).toHaveBeenCalledWith(
      expect.stringContaining('previewSize capped'),
      expect.objectContaining({ sectionId: 'assets', authored: MAX_PAGE_SIZE, applied: 25 })
    );
    // …and the clamp reported the half `assetPreviewSize` can no longer see.
    expect(
      warnings().filter((message) => message.includes('exceeds the route maximum'))
    ).toHaveLength(1);
    expect(mockLogger.warn).toHaveBeenCalledWith(
      expect.stringContaining('exceeds the route maximum'),
      expect.objectContaining({ sectionId: 'assets', authored: 500, applied: MAX_PAGE_SIZE })
    );
  });

  it('says nothing when no cap bites', () => {
    expect(assetPreviewSize(section({ bindings: { previewSize: 6 } }), 'gallery')).toBe(6);
    expect(warnings().filter((message) => message.includes('previewSize capped'))).toHaveLength(0);
  });
});

describe('assetKindOf', () => {
  it('reads the component, and anything that is not the table is a gallery', () => {
    expect(assetKindOf(section({ component: 'asset-table' }))).toBe('table');
    expect(assetKindOf(section({ component: 'asset-gallery' }))).toBe('gallery');
  });
});

describe('initialAssetTypeChip', () => {
  it('opens on `all` with no binding', () => {
    expect(initialAssetTypeChip(section())).toBe('all');
  });

  /**
   * `bindings.assetType` is the section's OPENING CHIP — a default, not a scope. It is the
   * only channel an author has for "start here", and reading it is what makes a pinned
   * section's first read carry that type instead of fetching everything and correcting
   * itself. `groupCounts.sectionPrimaryCount` deliberately does NOT read it any more:
   * a badge that tracked the initial value of transient UI went stale on the first click.
   */
  it('opens on the chip matching bindings.assetType — the authored default', () => {
    expect(initialAssetTypeChip(section({ bindings: { assetType: 'video' } }))).toBe('video');
    expect(initialAssetTypeChip(section({ bindings: { assetType: 'document' } }))).toBe('document');
  });

  it('falls back to `all` and says so once for a type with no fixed chip', () => {
    const pinned = section({ bindings: { assetType: 'caption' } });
    expect(initialAssetTypeChip(pinned)).toBe('all');
    expect(initialAssetTypeChip(pinned)).toBe('all');
    expect(warnings().filter((message) => message.includes('no fixed chip'))).toHaveLength(1);
  });

  it('ignores a blank or non-string binding', () => {
    expect(initialAssetTypeChip(section({ bindings: { assetType: '  ' } }))).toBe('all');
    expect(initialAssetTypeChip(section({ bindings: { assetType: 7 } }))).toBe('all');
    expect(warnings()).toHaveLength(0);
  });
});

// Saved-filter chips

describe('savedFilterChips', () => {
  const filter = (overrides: Partial<ViewSavedFilter> = {}): ViewSavedFilter => ({
    label: 'Photos',
    predicate: { field: 'tags', value: 'photo' },
    ...overrides,
  });

  it('has nothing to render when the section declares no savedFilters', () => {
    expect(savedFilterChips(section())).toEqual({ chips: [], dropped: [] });
  });

  it('keeps authored ORDER and builds a single-key predicates object', () => {
    const { chips } = savedFilterChips(
      section({
        savedFilters: [
          filter({ label: 'Docs', predicate: { field: 'tags', value: 'doc' } }),
          filter({ label: 'Photos', predicate: { field: 'tags', value: 'photo' } }),
        ],
      })
    );
    // Neither alphabetical nor reversed, so a re-sorting implementation fails.
    expect(chips.map((chip) => chip.label)).toEqual(['Docs', 'Photos']);
    expect(chips[0].predicates).toEqual({ tags: 'doc' });
    expect(Object.keys(chips[1].predicates)).toHaveLength(1);
    expect(chips.map((chip) => chip.index)).toEqual([0, 1]);
  });

  /**
   * The severe one. `value` is OPTIONAL in the schema, `JSON.stringify({f: undefined})` is
   * `"{}"`, and `section_common.py`'s `return decoded or None` maps `{}` to NO FILTER — so
   * the chip would render the UNFILTERED list while presenting itself as filtered.
   */
  it('REFUSES a valueless predicate, because {} means no filter on the route', () => {
    const { chips, dropped } = savedFilterChips(
      section({ savedFilters: [filter({ label: 'Approved', predicate: { field: 'status' } })] })
    );
    expect(chips).toEqual([]);
    expect(dropped).toEqual([
      { index: 0, label: 'Approved', field: 'status', reason: 'missing-value' },
    ]);
    expect(JSON.stringify({ status: undefined })).toBe('{}');
  });

  it('REFUSES an explicitly undefined value the same way', () => {
    const { chips, dropped } = savedFilterChips(
      section({
        savedFilters: [filter({ predicate: { field: 'status', value: undefined } })],
      })
    );
    expect(chips).toEqual([]);
    expect(dropped[0].reason).toBe('missing-value');
  });

  /**
   * Schema-legal ("any JSON type") and a 400 at `parse_predicates`, which would take the
   * whole section down. `null` is included because it is not a Python scalar, and NaN
   * because `JSON.stringify` turns it into `null`.
   */
  it.each([
    ['an array', ['a', 'b']],
    ['an object', { nested: true }],
    ['null', null],
    ['NaN', Number.NaN],
    ['Infinity', Number.POSITIVE_INFINITY],
  ])('REFUSES %s, which parse_predicates would 400 on', (_label, value) => {
    const { chips, dropped } = savedFilterChips(
      section({ savedFilters: [filter({ predicate: { field: 'tags', value } })] })
    );
    expect(chips).toEqual([]);
    expect(dropped[0].reason).toBe('non-scalar-value');
  });

  it.each([
    ['a string', 'photo'],
    ['a number', 4],
    ['zero', 0],
    ['a boolean', true],
    ['false', false],
    ['an empty string', ''],
  ])('ACCEPTS %s, which is a wire scalar', (_label, value) => {
    const { chips, dropped } = savedFilterChips(
      section({ savedFilters: [filter({ predicate: { field: 'tags', value } })] })
    );
    expect(dropped).toEqual([]);
    expect(chips[0].predicates).toEqual({ tags: value });
  });

  it.each([
    ['a blank label', { label: '   ', predicate: { field: 'tags', value: 'x' } }],
    ['a blank field', { label: 'Photos', predicate: { field: ' ', value: 'x' } }],
  ])('REFUSES %s', (_label, authored) => {
    const { chips, dropped } = savedFilterChips(
      section({ savedFilters: [authored as ViewSavedFilter] })
    );
    expect(chips).toEqual([]);
    expect(dropped[0].reason).toBe('blank');
  });

  it('warns ONCE per refused chip, naming the label and the reason', () => {
    const definition = section({
      savedFilters: [filter({ label: 'Approved', predicate: { field: 'status' } })],
    });
    savedFilterChips(definition);
    savedFilterChips(definition);
    expect(warnings().filter((message) => message.includes('refused'))).toHaveLength(1);
    expect(mockLogger.warn).toHaveBeenCalledWith(
      expect.stringContaining('refused'),
      expect.objectContaining({ label: 'Approved', reason: 'missing-value' })
    );
  });

  it('drops only the bad chips — a good neighbour still renders', () => {
    const { chips, dropped } = savedFilterChips(
      section({
        savedFilters: [
          filter({ label: 'Bad', predicate: { field: 'status' } }),
          filter({ label: 'Good', predicate: { field: 'tags', value: 'photo' } }),
        ],
      })
    );
    expect(chips.map((chip) => chip.label)).toEqual(['Good']);
    // The surviving chip keeps its AUTHORED index, so state cannot address the wrong one.
    expect(chips[0].index).toBe(1);
    expect(dropped).toHaveLength(1);
  });

  it('keeps the item assetType on the CHIP, separate from its predicates', () => {
    const { chips } = savedFilterChips(
      section({
        savedFilters: [
          filter({
            label: 'Photos',
            assetType: 'image',
            predicate: { field: 'tags', value: 'hero' },
          }),
        ],
      })
    );
    expect(chips[0].assetType).toBe('image');
    expect(chips[0].predicates).toEqual({ tags: 'hero' });
    expect(chips[0].predicates).not.toHaveProperty('assetType');
  });

  it('treats a blank item assetType as absent', () => {
    const { chips } = savedFilterChips(section({ savedFilters: [filter({ assetType: '  ' })] }));
    expect(chips[0].assetType).toBeNull();
  });

  /**
   * Refusal 4. The fixed chips close correction 2's typo class BY CONSTRUCTION — every
   * value comes from `ASSET_TYPE_CHIPS` — and the authored path left it wide open: an
   * unrecognised `assetType` is not a 400, it is a 200 with `items: []`, so
   * `assetType: 'Image'` produced the filtered-empty state under the author's own label with
   * no error anywhere. Checkable for exactly one reason: the wire vocabulary is CLOSED.
   */
  it.each([
    ['a capitalised member', 'Image'],
    ['a frontend-only AssetType', 'pdf'],
    ['a plural', 'images'],
    ['nonsense', 'phogotraph'],
  ])('REFUSES a saved filter whose own assetType is %s', (_label, assetType) => {
    const { chips, dropped } = savedFilterChips(
      section({ savedFilters: [filter({ label: 'Photos', assetType })] })
    );
    expect(chips).toEqual([]);
    expect(dropped[0]).toEqual({
      index: 0,
      label: 'Photos',
      field: 'tags',
      reason: 'unknown-asset-type',
    });
    expect(mockLogger.warn).toHaveBeenCalledWith(
      expect.stringContaining('refused'),
      expect.objectContaining({ reason: 'unknown-asset-type', assetType })
    );
  });

  /**
   * Every member of the CLOSED wire enum is accepted — including `data` and the legacy
   * `caption` spelling. The set is named explicitly (not derived from `ASSET_TYPE_MAP`)
   * because it is the wire contract; the map is the rendering translation.
   */
  it.each(ASSET_WIRE_TYPES)('ACCEPTS the wire member %s', (assetType) => {
    const { chips, dropped } = savedFilterChips(section({ savedFilters: [filter({ assetType })] }));
    expect(dropped).toEqual([]);
    expect(chips[0].assetType).toBe(assetType);
  });

  it('is the ten-member backend MediaType enum plus the legacy caption alias', () => {
    expect([...ASSET_WIRE_TYPES].sort()).toEqual([
      'archive',
      'audio',
      'caption',
      'data',
      'document',
      'image',
      'model',
      'other',
      'project',
      'timed_text',
      'video',
    ]);
    // ASSET_TYPE_MAP now covers the full wire vocabulary (the media-type
    // migration realignment): the wire set stays named explicitly because it
    // is the wire contract, but every member must have a rendering translation.
    for (const wireType of ASSET_WIRE_TYPES) {
      expect(ASSET_TYPE_MAP[wireType]).toBeDefined();
    }
    // …and every fixed chip's wire value is inside the enum, so the two cannot diverge.
    for (const chip of ASSET_TYPE_CHIPS) {
      if (chip.assetType !== null) expect(ASSET_WIRE_TYPES).toContain(chip.assetType);
    }
  });
});

// Which empty state a settled-with-nothing section draws

describe('entityHasNoAssets', () => {
  /**
   * The term that stops a pinned section telling an assetless entity it has assets.
   * `bindings.assetType` is a DEFAULT, so a pinned section is `isFiltered` from its first
   * paint — keying the two empties on `isFiltered` alone made the designed state
   * unreachable for every pinned section.
   */
  it('is true for a genuinely empty entity, whatever its byType buckets say', () => {
    expect(entityHasNoAssets(summary({ total: 0, byType: [] }))).toBe(true);
  });

  it('is false as soon as the entity has any asset, including in an UNNAMED bucket', () => {
    expect(
      entityHasNoAssets(summary({ total: 4, byType: [{ assetType: 'image', count: 4 }] }))
    ).toBe(false);
    // `all` is the total and never a sum, so a caption-only entity is still populated.
    expect(
      entityHasNoAssets(summary({ total: 5, byType: [{ assetType: 'caption', count: 5 }] }))
    ).toBe(false);
  });

  /** Countless is not zero: an unknown population may not be asserted either way. */
  it('is false while the summary has not landed', () => {
    expect(entityHasNoAssets(undefined)).toBe(false);
    expect(assetChipCount('all', undefined)).toBeNull();
  });
});

// The active filter → request params

describe('activeFilterParams', () => {
  const savedFilter: AssetSavedFilterChip = {
    index: 0,
    label: 'Photos',
    assetType: 'image',
    predicates: { tags: 'hero' },
  };

  it('`all` with no saved filter emits NEITHER key', () => {
    expect(activeFilterParams({ type: 'all', savedFilter: null })).toEqual({});
  });

  it('a named chip emits assetType and no predicates', () => {
    expect(activeFilterParams({ type: 'video', savedFilter: null })).toEqual({
      assetType: 'video',
    });
  });

  /**
   * The one-character-looking mistake with a silent-empty result: merged into
   * `predicates`, the item's `assetType` becomes a term on `predicates.assetType`, and the
   * projection's alias map is `type` → `asset_type` — never `assetType` — so it matches
   * nothing. Both halves asserted.
   */
  it('puts a saved filter assetType on the PARAM and never inside predicates', () => {
    const params = activeFilterParams({ type: 'all', savedFilter });
    expect(params.assetType).toBe('image');
    expect(params.predicates).toEqual({ tags: 'hero' });
    expect(params.predicates).not.toHaveProperty('assetType');
  });

  it('omits assetType entirely for a saved filter that does not set one', () => {
    const params = activeFilterParams({
      type: 'all',
      savedFilter: { ...savedFilter, assetType: null },
    });
    expect(params).not.toHaveProperty('assetType');
    expect(params.predicates).toEqual({ tags: 'hero' });
  });

  it('isFilteredActive tells `all` + nothing apart from every other state', () => {
    expect(isFilteredActive({ type: 'all', savedFilter: null })).toBe(false);
    expect(isFilteredActive({ type: 'video', savedFilter: null })).toBe(true);
    expect(isFilteredActive({ type: 'all', savedFilter })).toBe(true);
  });
});

// Rows

describe('row helpers', () => {
  it('reads the tombstone flag from display, which is where the route puts it', () => {
    expect(isAssetTombstone(row({ tombstone: true }))).toBe(true);
    expect(isAssetTombstone(row())).toBe(false);
  });

  /**
   * The `??`-vs-`||` trap. `build_asset_display` returns `title: ""` — the empty STRING —
   * for a never-resolved asset, so `??` renders nothing at all.
   */
  it('falls back for a blank title, which is what a never-resolved tombstone carries', () => {
    expect(assetTitle(row({ title: '' }), 'Untitled')).toBe('Untitled');
    expect(assetTitle(row({ title: '   ' }), 'Untitled')).toBe('Untitled');
    expect(assetTitle(row({ title: null }), 'Untitled')).toBe('Untitled');
    expect(assetTitle(row({ title: 'STAGE_A' }), 'Untitled')).toBe('STAGE_A');
    // The `??` an implementation would reach for first produces the empty string.
    expect(row({ title: '' }).display.title ?? 'Untitled').toBe('');
  });

  it('treats a blank thumbnail as absent so the tile draws its glyph ground', () => {
    expect(assetThumbnail(row({ thumbnail: '/media/thumb/a.webp' }))).toBe('/media/thumb/a.webp');
    expect(assetThumbnail(row({ thumbnail: '' }))).toBeNull();
    expect(assetThumbnail(row({ thumbnail: null }))).toBeNull();
  });
});

// Glyphs

describe('assetTypeGlyphKey', () => {
  it.each([
    ['video', 'video'],
    ['audio', 'audio'],
    ['image', 'image'],
    ['document', 'document'],
  ])('the four named chip types get their own glyph: %s', (wireType, glyph) => {
    expect(assetTypeGlyphKey(wireType)).toBe(glyph);
  });

  /** Normalised through the EXPORTED `ASSET_TYPE_MAP`, so `model`/`project` follow it. */
  it.each([
    ['model', 'model'],
    ['project', 'model'],
    ['archive', 'archive'],
  ])('a wire type outside the chip row still resolves: %s', (wireType, glyph) => {
    expect(assetTypeGlyphKey(wireType)).toBe(glyph);
  });

  it('folds caption to the document glyph, as the search transform does', () => {
    expect(assetTypeGlyphKey('caption')).toBe('document');
  });

  it('gives a tombstone (empty asset_type) and an unknown type the generic file glyph', () => {
    expect(assetTypeGlyphKey('')).toBe('file');
    expect(assetTypeGlyphKey(null)).toBe('file');
    expect(assetTypeGlyphKey(undefined)).toBe('file');
    expect(assetTypeGlyphKey('other')).toBe('file');
    expect(assetTypeGlyphKey('nonsense')).toBe('file');
  });

  it('is case-insensitive, because the wire is not guaranteed lowercase', () => {
    expect(assetTypeGlyphKey('VIDEO')).toBe('video');
  });

  /**
   * The glyph table must be TOTAL over the fold's output, or a wire type resolves to a
   * key with no icon and the tile renders `undefined` as a component (a React throw
   * inside the section boundary). Both directions, the registry gate's shape.
   */
  it('the glyph table is total over the glyph vocabulary, both directions', () => {
    const expected = ['archive', 'audio', 'code', 'document', 'file', 'image', 'model', 'video'];
    expect(Object.keys(ASSET_GLYPHS).sort()).toEqual(expected);
    for (const key of expected) {
      expect(ASSET_GLYPHS[key as keyof typeof ASSET_GLYPHS], key).toBeDefined();
    }
  });

  /**
   * The fold's output is inside the table for every value either vocabulary can produce
   * — the nine wire `MediaType` members plus everything `ASSET_TYPE_MAP` maps to.
   */
  it('every wire MediaType member folds to a key the table has', () => {
    const wireMediaTypes = [
      'video',
      'audio',
      'image',
      'caption',
      'document',
      'project',
      'model',
      'archive',
      'other',
    ];
    for (const wireType of wireMediaTypes) {
      expect(ASSET_GLYPHS[assetTypeGlyphKey(wireType)], wireType).toBeDefined();
    }
  });
});

// Aspect

describe('assetAspectClass', () => {
  /**
   * Tailwind has no safelist here, so an interpolated `aspect-[${x}]` produces NO styling.
   * Every value is a literal in the record, and the record covers the contract's closed
   * enum exactly.
   */
  it('maps all four contract members to literal classes', () => {
    expect(Object.keys(ASSET_ASPECT_CLASSES).sort()).toEqual(['16:10', '16:9', '2:3', '4:5']);
    for (const value of Object.values(ASSET_ASPECT_CLASSES)) {
      expect(value).toMatch(/^aspect-\[\d+\/\d+\]$/);
    }
  });

  it('reads section.style.aspect', () => {
    expect(assetAspectClass(section({ style: { aspect: '4:5' } }))).toBe('aspect-[4/5]');
    expect(assetAspectClass(section({ style: { aspect: '2:3' } }))).toBe('aspect-[2/3]');
  });

  /** Applied IN CODE, the same precedent as `header.aspect`. */
  it('defaults to 16:9, because a mixed gallery is mostly video and image thumbs', () => {
    expect(DEFAULT_ASSET_ASPECT).toBe('16:9');
    expect(assetAspectClass(section())).toBe('aspect-[16/9]');
    expect(assetAspectClass(section({ style: {} }))).toBe('aspect-[16/9]');
  });

  it('degrades an out-of-contract value rather than producing no class', () => {
    const bogus = section({ style: { aspect: '3:1' } as never });
    expect(assetAspectClass(bogus)).toBe('aspect-[16/9]');
  });
});
