/**
 * The primary-count rule.
 *
 * The load-bearing distinction these rows protect: **`null` (countless, no badge)
 * is not `0` (a real, honest zero)**. Episode's "Events 0" chip is deliberate —
 * "a gap, not a hidden section" — so a genuine zero must never be suppressed as if
 * the section could not be counted, and a countless section must never render a
 * fabricated `0`.
 *
 * Every number here comes from the context summary. Nothing in this
 * module fetches, which is what makes "counts precede lists" true.
 */

import { describe, expect, it } from 'vitest';

import { bandChipCounts, groupChipCount, sectionPrimaryCount } from '../groupCounts';
import type { SectionBand } from '../layout';
import type { ContextSummary, RelationshipTypeOption } from '../../api';
import type { ViewSectionDefinition } from '../types';

/** A relationship-type catalog entry with the fields this module reads. */
function catalogEntry(
  overrides: Partial<RelationshipTypeOption> & Pick<RelationshipTypeOption, 'id'>
): RelationshipTypeOption {
  return {
    displayName: overrides.id,
    reverseLabel: '',
    sourceTypes: [],
    targetTypes: [],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints: {},
    origin: 'system',
    ...overrides,
  };
}

function section(
  component: string,
  overrides: Partial<ViewSectionDefinition> = {}
): ViewSectionDefinition {
  return { id: `sec-${component}-${overrides.label ?? ''}`, component, ...overrides };
}

function summary(overrides: Partial<ContextSummary['counts']> = {}): ContextSummary {
  return {
    entityId: 'ent-1',
    entityType: 'person',
    view: { entityType: 'person', scope: 'tenant', version: 3, rung: 'tenant' },
    counts: {
      relationships: [],
      assets: { total: 0, byType: [] },
      ...overrides,
    },
    ancestry: [],
    actions: {},
  };
}

describe('relationship sections', () => {
  /**
   * The badge counts the direction the SECTION reads.
   *
   * The first version summed both halves because `relationshipProfile` names no direction
   * and nothing here could derive one. It now goes through the same
   * `resolveDirection` the section read uses — with no catalog and no
   * `bindings.direction` that derives `outgoing`, which is the direction the section
   * will fetch, so the chip and the rows agree.
   *
   * The `incoming: 2` row is what makes this row load-bearing: summing both halves
   * would answer 9.
   */
  it('counts ONE direction — the half the section will render', () => {
    const context = summary({
      relationships: [
        { relationshipType: 'appearsIn', direction: 'outgoing', count: 7 },
        { relationshipType: 'appearsIn', direction: 'incoming', count: 2 },
        { relationshipType: 'filmedAt', direction: 'outgoing', count: 99 },
      ],
    });
    const appearances = section('relationship-table', {
      relationshipProfile: { relationshipType: 'appearsIn' },
    });
    expect(sectionPrimaryCount(appearances, context)).toBe(7);
  });

  /**
   * A `counterpartTypes` filter makes the section render a SUBSET of its type's edges
   * (`mentions` restricted to people). The summary counts the relationship per
   * (type, direction) with no counterpart-type breakdown, so a badge fed from it would
   * print a number larger than the rows the reader sees and larger than the section's
   * own filtered footer total. Countless instead — the read carries the accurate total.
   */
  it('is countless when the section filters by counterpartTypes', () => {
    const context = summary({
      relationships: [{ relationshipType: 'mentions', direction: 'outgoing', count: 12 }],
    });
    const filtered = section('relationship-list', {
      relationshipProfile: { relationshipType: 'mentions', counterpartTypes: ['person'] },
    });
    expect(sectionPrimaryCount(filtered, context)).toBeNull();

    // Same section WITHOUT the filter still counts, so the guard is the filter and not
    // the relationship type.
    const unfiltered = section('relationship-list', {
      relationshipProfile: { relationshipType: 'mentions' },
    });
    expect(sectionPrimaryCount(unfiltered, context)).toBe(12);
  });

  /**
   * A filter that admits every type the contract can put on the far side selects every
   * edge the summary counts — so it is no filter, and the badge counts. Seen on a
   * narrative object's page: "Appears in scenes" filtered to `narrative-scene`, the only
   * source `features-object` admits, fell out of the Story badge, which read 1 over three
   * rendered items.
   */
  it('counts a filter that admits every possible counterpart type', () => {
    const context = summary({
      relationships: [
        { relationshipType: 'features-object', direction: 'incoming', count: 2 },
        { relationshipType: 'needed-by', direction: 'outgoing', count: 1 },
      ],
    });
    context.entityType = 'narrative-object';
    const catalog = [
      catalogEntry({
        id: 'features-object',
        sourceTypes: ['narrative-scene'],
        targetTypes: ['narrative-object'],
      }),
      catalogEntry({
        id: 'needed-by',
        sourceTypes: ['narrative-object'],
        targetTypes: ['character'],
      }),
    ];
    const appearsIn = section('relationship-list', {
      relationshipProfile: {
        relationshipType: 'features-object',
        counterpartTypes: ['narrative-scene'],
      },
    });
    expect(sectionPrimaryCount(appearsIn, context, catalog)).toBe(2);
    const neededBy = section('relationship-list', {
      relationshipProfile: { relationshipType: 'needed-by' },
    });
    expect(groupChipCount([appearsIn, neededBy], context, catalog)).toBe(3);
    // Without the catalog the filter cannot be judged, so it stays countless.
    expect(sectionPrimaryCount(appearsIn, context)).toBeNull();
  });

  /**
   * The pairs decide what "possible" means: `depicts` into a narrative object comes from
   * a production object OR an asset (a CG model). A Props section filtered to production
   * objects really is a subset, so it stays countless; a set's "Stands in for", whose
   * only pair from `production-set` reaches a narrative location, counts.
   */
  it('judges the filter against the endpoint pairs for the page type', () => {
    const depicts = catalogEntry({
      id: 'depicts',
      sourceTypes: ['location', 'production-object', 'production-set', 'asset'],
      targetTypes: ['narrative-location', 'narrative-object'],
      endpointPairs: [
        { source: 'location', target: 'narrative-location', edgeValues: {} },
        { source: 'production-set', target: 'narrative-location', edgeValues: {} },
        { source: 'production-object', target: 'narrative-object', edgeValues: {} },
        { source: 'asset', target: 'narrative-object', edgeValues: {} },
      ],
    });
    const onObject = summary({
      relationships: [{ relationshipType: 'depicts', direction: 'incoming', count: 3 }],
    });
    onObject.entityType = 'narrative-object';
    const props = section('relationship-list', {
      relationshipProfile: { relationshipType: 'depicts', counterpartTypes: ['production-object'] },
    });
    expect(sectionPrimaryCount(props, onObject, [depicts])).toBeNull();

    const onSet = summary({
      relationships: [{ relationshipType: 'depicts', direction: 'outgoing', count: 1 }],
    });
    onSet.entityType = 'production-set';
    const standsInFor = section('relationship-list', {
      relationshipProfile: {
        relationshipType: 'depicts',
        counterpartTypes: ['narrative-location'],
      },
    });
    expect(sectionPrimaryCount(standsInFor, onSet, [depicts])).toBe(1);
  });

  /**
   * The case a blanket `outgoing` default gets backwards, and the reason the model derives
   * rather than defaults: for `performedIn` (source Person, target Title) a Cast
   * section on a TITLE reads `incoming`, so its badge must count the incoming half.
   *
   * Both halves are populated and they differ, so an implementation that summed
   * them, or that picked the wrong one, produces a different number than 4.
   */
  it('counts the INCOMING half when the catalog puts the page type on the target side', () => {
    const context = summary({
      relationships: [
        { relationshipType: 'performedIn', direction: 'incoming', count: 4 },
        { relationshipType: 'performedIn', direction: 'outgoing', count: 1 },
      ],
    });
    context.entityType = 'title';
    const cast = section('relationship-table', {
      relationshipProfile: { relationshipType: 'performedIn' },
    });
    expect(
      sectionPrimaryCount(cast, context, [
        {
          id: 'performedIn',
          displayName: 'Performed in',
          reverseLabel: 'Cast',
          sourceTypes: ['person'],
          targetTypes: ['title'],
          cardinality: 'many_to_many',
          allowCircular: false,
          endpointConstraints: {},
          origin: 'system',
        },
      ])
    ).toBe(4);
  });

  /** `bindings.direction` is the authored override and outranks the derivation. */
  it('honours bindings.direction over the catalog derivation', () => {
    const context = summary({
      relationships: [
        { relationshipType: 'performedIn', direction: 'incoming', count: 4 },
        { relationshipType: 'performedIn', direction: 'outgoing', count: 1 },
      ],
    });
    context.entityType = 'title';
    const pinned = section('relationship-table', {
      relationshipProfile: { relationshipType: 'performedIn' },
      bindings: { direction: 'outgoing' },
    });
    expect(
      sectionPrimaryCount(pinned, context, [
        {
          id: 'performedIn',
          displayName: 'Performed in',
          reverseLabel: 'Cast',
          sourceTypes: ['person'],
          targetTypes: ['title'],
          cardinality: 'many_to_many',
          allowCircular: false,
          endpointConstraints: {},
          origin: 'system',
        },
      ])
    ).toBe(1);
  });

  /** A real zero is a real zero. "Events 0" is the product's honesty, not a bug. */
  it('reports 0 for a configured type with no rows — never suppressed', () => {
    const events = section('relationship-list', {
      relationshipProfile: { relationshipType: 'eventAt' },
    });
    expect(sectionPrimaryCount(events, summary())).toBe(0);
  });

  /**
   * Countless rather than `0`: with no relationship type there is nothing to sum,
   * and `0` would be a fabricated fact in a UI where `0` is a deliberate claim.
   */
  it('is countless when the section has no relationship profile', () => {
    expect(sectionPrimaryCount(section('relationship-list'), summary())).toBeNull();
  });
});

describe('sequence strip', () => {
  it('caps at 2 — the strip renders prev/current/next, so 0–2 neighbours', () => {
    const context = summary({
      relationships: [{ relationshipType: 'nextEpisode', direction: 'outgoing', count: 12 }],
    });
    const strip = section('sequence-strip', {
      relationshipProfile: { relationshipType: 'nextEpisode' },
    });
    expect(sectionPrimaryCount(strip, context)).toBe(2);
  });

  it('reports the real number below the cap', () => {
    const context = summary({
      relationships: [{ relationshipType: 'nextEpisode', direction: 'outgoing', count: 1 }],
    });
    const strip = section('sequence-strip', {
      relationshipProfile: { relationshipType: 'nextEpisode' },
    });
    expect(sectionPrimaryCount(strip, context)).toBe(1);
  });
});

describe('hierarchy cards', () => {
  it('counts the summary ancestry chain for its relationship type', () => {
    const context = summary();
    context.ancestry = [
      {
        relationshipType: 'partOf',
        truncated: false,
        chain: [
          { entityId: 's1', title: 'Season 1', entityTypeId: 'season', tombstone: false },
          { entityId: 'sh1', title: 'The Show', entityTypeId: 'show', tombstone: false },
        ],
      },
    ];
    const cards = section('hierarchy-cards', {
      relationshipProfile: { relationshipType: 'partOf' },
    });
    expect(sectionPrimaryCount(cards, context)).toBe(2);
  });

  it('reports 0 when the entity has no ancestry of that type', () => {
    const cards = section('hierarchy-cards', {
      relationshipProfile: { relationshipType: 'partOf' },
    });
    expect(sectionPrimaryCount(cards, summary())).toBe(0);
  });
});

/**
 * The asset badge counts what the section can REACH.
 *
 * **This block changed behaviour; it was not relaxed.** It used to pin
 * `bindings.assetType` as a scope: a section binding `video` got a badge of 3 while its
 * total was 18. That arm was written when both asset components were STUBS — a guess
 * at how an asset section would be scoped, made before the component with the chip row
 * existed. Building the chip row found out: the section requires all five fixed chips
 * to render, so the reader always has an escape, and the filtered-empty state's own
 * clear-filter affordance IS one. Read as a pin, the badge counted videos while the section
 * showed everything, permanently — so the field is a DEFAULT (the opening chip) and the
 * badge counts the definition-invariant total, which cannot go stale when the reader moves.
 *
 * Every expectation below is DERIVED from the fixture (`context.counts.assets.total`) rather
 * than restated, and the fixtures are built so the total differs from every `byType` count —
 * which is what makes the last row able to fail.
 */
describe('asset sections', () => {
  /** total ≠ any single bucket, and no bucket equals another, so every arm is separable. */
  function assetSummary() {
    return summary({
      assets: {
        total: 18,
        byType: [
          { assetType: 'video', count: 3 },
          { assetType: 'image', count: 14 },
        ],
      },
    });
  }

  it('counts the total for an unpinned section', () => {
    const context = assetSummary();
    expect(sectionPrimaryCount(section('asset-gallery'), context)).toBe(
      context.counts.assets.total
    );
    expect(sectionPrimaryCount(section('asset-table'), context)).toBe(context.counts.assets.total);
  });

  /**
   * The row that would fail if the arm went back to reading `bindings.assetType`: the pinned
   * type's bucket is 3 and the answer must be the total. Both components, because the pin was
   * read for both.
   */
  it.each(['asset-gallery', 'asset-table'])(
    'counts the total for a %s that pins an asset type — the chip row can reach every type',
    (component) => {
      const context = assetSummary();
      const pinned = section(component, { bindings: { assetType: 'video' } });
      expect(sectionPrimaryCount(pinned, context)).toBe(context.counts.assets.total);
      // The number the old pin-reading arm produced. `bindings.assetType` is the section's
      // OPENING CHIP, and a badge tracking the initial value of transient UI goes stale on
      // the reader's first click.
      const pinnedBucket = context.counts.assets.byType.find(
        (row) => row.assetType === 'video'
      )!.count;
      expect(sectionPrimaryCount(pinned, context)).not.toBe(pinnedBucket);
    }
  );

  /**
   * The other half of the old pin: a bound type with no bucket used to read `0` against a
   * total of 18, so the badge claimed the section was empty while it opened on `all`'s rows.
   */
  it('counts the total for a section pinning a type with NO bucket, not zero', () => {
    const context = assetSummary();
    const pinned = section('asset-table', { bindings: { assetType: 'audio' } });
    expect(sectionPrimaryCount(pinned, context)).toBe(context.counts.assets.total);
    expect(sectionPrimaryCount(pinned, context)).not.toBe(0);
  });

  /**
   * The two original rules survive the change EXACTLY, which is the point of folding
   * this fix into this arm rather than adding an exception to it.
   */
  it('renders a real zero, and is never countless for a configured asset section', () => {
    const empty = summary({ assets: { total: 0, byType: [] } });
    expect(sectionPrimaryCount(section('asset-gallery'), empty)).toBe(0);
    expect(sectionPrimaryCount(section('asset-gallery'), empty)).not.toBeNull();
    // Countless is reserved for "the summary has not landed", which is the page-open window.
    expect(sectionPrimaryCount(section('asset-gallery'), undefined)).toBeNull();
  });

  it('degrades a non-finite wire total to zero rather than badging NaN', () => {
    const broken = summary({ assets: { total: Number.NaN, byType: [] } });
    expect(sectionPrimaryCount(section('asset-table'), broken)).toBe(0);
  });
});

describe('countless components', () => {
  /**
   * The timeline is countless *in this story* specifically: its marker count is
   * section-query-borne, so it arrives with the timeline's own query rather than
   * with the summary, which exempts it from counts-precede-lists.
   */
  it.each(['timeline', 'metadata-table', 'field-group', 'map', 'graph-launcher', 'help-block'])(
    '%s contributes nothing and renders no badge',
    (component) => {
      expect(sectionPrimaryCount(section(component), summary())).toBeNull();
    }
  );

  it('an unknown component is countless', () => {
    expect(sectionPrimaryCount(section('crystal-ball'), summary())).toBeNull();
  });

  it('everything is countless while the summary is still in flight', () => {
    const appearances = section('relationship-table', {
      relationshipProfile: { relationshipType: 'appearsIn' },
    });
    expect(sectionPrimaryCount(appearances, undefined)).toBeNull();
  });
});

describe('groupChipCount', () => {
  /**
   * The worked example DESIGN pins (Person page): the *Related* group holds three
   * relationship-card sections (4 · 3 · 2) plus a countless graph launcher, and its
   * chip reads 9.
   */
  it('Person "Related" = 4 + 3 + 2 = 9, with the graph launcher contributing nothing', () => {
    const context = summary({
      relationships: [
        { relationshipType: 'locatedAt', direction: 'outgoing', count: 4 },
        { relationshipType: 'eventAt', direction: 'outgoing', count: 3 },
        { relationshipType: 'memberOf', direction: 'outgoing', count: 2 },
      ],
    });
    const members: ViewSectionDefinition[] = [
      {
        id: 'locations',
        component: 'relationship-list',
        relationshipProfile: { relationshipType: 'locatedAt', renderer: 'cards' },
      },
      {
        id: 'events',
        component: 'relationship-list',
        relationshipProfile: { relationshipType: 'eventAt', renderer: 'cards' },
      },
      {
        id: 'orgs',
        component: 'relationship-list',
        relationshipProfile: { relationshipType: 'memberOf', renderer: 'cards' },
      },
      { id: 'graph', component: 'graph-launcher' },
    ];
    expect(groupChipCount(members, context)).toBe(9);
  });

  it('a group whose members are ALL countless has no count at all', () => {
    const members = [section('metadata-table'), section('help-block'), section('map')];
    expect(groupChipCount(members, summary())).toBeNull();
  });

  it('a group with one countable member at zero reads 0, not "no count"', () => {
    const members: ViewSectionDefinition[] = [
      { id: 'help', component: 'help-block' },
      {
        id: 'events',
        component: 'relationship-list',
        relationshipProfile: { relationshipType: 'eventAt' },
      },
    ];
    expect(groupChipCount(members, summary())).toBe(0);
  });

  it('an empty group has no count', () => {
    expect(groupChipCount([], summary())).toBeNull();
  });
});

describe('bandChipCounts', () => {
  it('keys the counts by group id', () => {
    const context = summary({
      relationships: [{ relationshipType: 'appearsIn', direction: 'outgoing', count: 5 }],
    });
    const bands: SectionBand[] = [
      {
        group: { id: 'appearances', label: 'Appearances & credits', chipLabel: 'Appearances' },
        sections: [
          {
            id: 'a1',
            component: 'relationship-table',
            relationshipProfile: { relationshipType: 'appearsIn' },
          },
        ],
      },
      { group: { id: 'about', label: 'About' }, sections: [section('metadata-table')] },
    ];
    const counts = bandChipCounts(bands, context);
    expect(counts.get('appearances')).toBe(5);
    expect(counts.get('about')).toBeNull();
  });
});
