/**
 * The relationship sections' pure model.
 *
 * Table-testable with no DOM, no router and no provider, which is the point of the
 * module: the five things the contract cannot say (direction, a sortable field, an
 * edge field's TYPE, a preview size, and when a footer is honest) are all decided
 * here, so they are all assertable here.
 *
 * Two rows carry claims that are worth naming because they are the ones a plausible
 * shortcut gets wrong:
 *
 * - the authored edge-field order is asserted against a list that is **neither
 *   alphabetical nor the object-key order of the row it reads**, so a fallback to
 *   either fails;
 * - the `incoming` derivation is asserted with BOTH endpoint lists populated and
 *   different, so an implementation that summed, guessed, or defaulted answers
 *   something else.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

import type { RelationshipSectionRow, RelationshipTypeOption } from '../../api';
import {
  RELATIONSHIP_CARDS_SKELETON,
  RELATIONSHIP_CHIPS_SKELETON,
  SECTION_SKELETONS,
} from '../sectionSkeletons';
import type { ViewRelationshipProfile, ViewSectionDefinition } from '../types';
import {
  counterpartSubtitle,
  EDGE_TAG_MAX_LENGTH,
  RELATIONSHIP_PREVIEW_DEFAULTS,
  SECTION_SORT_FIELDS,
  SEQUENCE_STRIP_DIRECTIONS,
  classifyEdgeValue,
  counterpartTitle,
  counterpartTypeLabels,
  counterpartTypeSlugs,
  decideDirection,
  edgeColumns,
  edgeValueOf,
  hierarchyCards,
  isTombstone,
  isYearOnlyPart,
  overflowFooter,
  previewKindOfListRenderer,
  relationshipPreviewSize,
  relationshipProfileOf,
  rendererOf,
  resetRelationshipSectionWarnings,
  resolveDirection,
  resolveSort,
  counterpartCardModel,
} from '../relationships/relationshipSectionModel';

// Fixtures

function section(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return { id: 'sec-1', component: 'relationship-table', ...overrides };
}

function profile(overrides: Partial<ViewRelationshipProfile> = {}): ViewRelationshipProfile {
  return { relationshipType: 'performedIn', ...overrides };
}

/**
 * A relationship-type catalog entry.
 *
 * `sourceTypes` / `targetTypes` are always both stated: an entry with one side
 * empty could not distinguish "derived from the target list" from "fell back",
 * because an empty list means UNCONSTRAINED on the wire.
 */
function relationshipType(overrides: Partial<RelationshipTypeOption> = {}): RelationshipTypeOption {
  return {
    id: 'performedIn',
    displayName: 'Performed in',
    reverseLabel: 'Cast',
    sourceTypes: ['person'],
    targetTypes: ['title'],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints: {},
    origin: 'system',
    ...overrides,
  };
}

function row(overrides: Partial<RelationshipSectionRow> = {}): RelationshipSectionRow {
  return {
    relationshipId: 'rel-1',
    relationshipType: 'performedIn',
    direction: 'incoming',
    counterpart: {
      entityId: 'ent-2',
      title: 'Ada Lovelace',
      entityTypeId: 'person',
      tombstone: false,
    },
    metadata: {},
    createdAt: '2026-01-02T00:00:00Z',
    ...overrides,
  };
}

/** The identity humanizer the components pass in, stubbed to something visible. */
const humanize = (field: string) => `H:${field}`;

beforeEach(() => {
  vi.clearAllMocks();
  // "Exactly one warning" is a claim about a RUN; a module-level dedupe that
  // outlived a test would make the next test asserting it see zero.
  resetRelationshipSectionWarnings();
});

// The profile

describe('relationshipProfileOf', () => {
  it('returns the profile when it names a relationship type', () => {
    expect(relationshipProfileOf(section({ relationshipProfile: profile() }))).not.toBeNull();
  });

  it('is null with no profile at all — the authoring gap', () => {
    expect(relationshipProfileOf(section())).toBeNull();
  });

  it('is null for a blank relationship type, which the route would 400 on', () => {
    expect(
      relationshipProfileOf(section({ relationshipProfile: { relationshipType: '  ' } }))
    ).toBeNull();
  });
});

// Direction

describe('resolveDirection', () => {
  it('takes bindings.direction when it is a legal value', () => {
    // The catalog would derive `incoming` here, so the authored value is what is
    // being observed rather than a coincidence.
    expect(
      resolveDirection({
        section: section({
          relationshipProfile: profile(),
          bindings: { direction: 'outgoing' },
        }),
        entityTypeId: 'title',
        relationshipTypes: [relationshipType()],
      })
    ).toBe('outgoing');
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  it('ignores a bindings.direction that is not incoming/outgoing', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile(), bindings: { direction: 'both' } }),
        entityTypeId: 'title',
        relationshipTypes: [relationshipType()],
      })
    ).toBe('incoming');
  });

  it('derives outgoing when the page type is only on the SOURCE side', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'person',
        relationshipTypes: [relationshipType()],
      })
    ).toBe('outgoing');
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  /**
   * The case a blanket `outgoing` default renders backwards: a Cast section on a
   * TITLE needs the incoming half of `performedIn`.
   */
  it('derives incoming when the page type is only on the TARGET side', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'title',
        relationshipTypes: [relationshipType()],
      })
    ).toBe('incoming');
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  it('is case- and whitespace-insensitive about the slugs', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile({ relationshipType: ' PerformedIn ' }) }),
        entityTypeId: ' Title ',
        relationshipTypes: [relationshipType({ id: 'performedin', targetTypes: ['TITLE'] })],
      })
    ).toBe('incoming');
  });

  it('falls back to outgoing with ONE warning when the type admits the page type on both sides', () => {
    const target = section({ relationshipProfile: profile({ relationshipType: 'relatedTo' }) });
    const catalog = [
      relationshipType({ id: 'relatedTo', sourceTypes: ['person'], targetTypes: ['person'] }),
    ];
    expect(
      resolveDirection({ section: target, entityTypeId: 'person', relationshipTypes: catalog })
    ).toBe('outgoing');
    // Re-resolved on every render in production, so the dedupe is the assertion.
    resolveDirection({ section: target, entityTypeId: 'person', relationshipTypes: catalog });
    resolveDirection({ section: target, entityTypeId: 'person', relationshipTypes: catalog });
    expect(mockLogger.warn).toHaveBeenCalledTimes(1);
    expect(mockLogger.warn.mock.calls[0][1]).toMatchObject({
      sectionId: 'sec-1',
      relationshipType: 'relatedTo',
      entityTypeId: 'person',
      catalogLoaded: true,
      typeInCatalog: true,
    });
  });

  it('falls back to outgoing with a warning when neither side names the page type', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'location',
        relationshipTypes: [relationshipType()],
      })
    ).toBe('outgoing');
    expect(mockLogger.warn).toHaveBeenCalledTimes(1);
  });

  it('falls back to outgoing when the catalog has not landed, without warning', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'title',
        relationshipTypes: undefined,
      })
    ).toBe('outgoing');
    // An unanswered question is not an undecidable one. This condition holds on
    // EVERY cold page open, for types that derive perfectly well one tick later, so
    // a warning here would be a report of a non-event.
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  it('falls back to outgoing WITH a warning once a failed catalog read has settled', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'title',
        relationshipTypes: undefined,
        catalogSettled: true,
      })
    ).toBe('outgoing');
    expect(mockLogger.warn).toHaveBeenCalledTimes(1);
    expect(mockLogger.warn.mock.calls[0][1]).toMatchObject({
      catalogLoaded: false,
      typeInCatalog: false,
    });
  });

  it('falls back to outgoing with a warning when the page type is not known yet', () => {
    expect(
      resolveDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: null,
        relationshipTypes: [relationshipType()],
      })
    ).toBe('outgoing');
    expect(mockLogger.warn.mock.calls[0][1]).toMatchObject({ entityTypeId: null });
  });
});

// Decidedness, which is what holds the read

describe('decideDirection', () => {
  /**
   * The whole direction fix in one row. `direction` rides in the section query key, so a
   * direction produced before the catalog answered is not a fallback — it is a
   * request for the wrong half, and on this exact fixture (a Cast section over a
   * Title) the wrong half is the EMPTY one.
   */
  it('is UNDECIDED while the catalog is still in flight', () => {
    expect(
      decideDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'title',
        relationshipTypes: undefined,
        catalogSettled: false,
      })
    ).toEqual({ direction: 'outgoing', decided: false });
  });

  it('is decided as incoming once the catalog answers', () => {
    expect(
      decideDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'title',
        relationshipTypes: [relationshipType()],
        catalogSettled: true,
      })
    ).toEqual({ direction: 'incoming', decided: true });
  });

  /** An authored override needs no catalog, so it must not wait for one. */
  it('is decided immediately from bindings.direction, catalog or no catalog', () => {
    expect(
      decideDirection({
        section: section({
          relationshipProfile: profile(),
          bindings: { direction: 'incoming' },
        }),
        entityTypeId: 'title',
        relationshipTypes: undefined,
        catalogSettled: false,
      })
    ).toEqual({ direction: 'incoming', decided: true });
  });

  /** A failed catalog read is an answer: nothing more is coming, so stop waiting. */
  it('is decided as outgoing once a failed catalog read has settled', () => {
    expect(
      decideDirection({
        section: section({ relationshipProfile: profile() }),
        entityTypeId: 'title',
        relationshipTypes: undefined,
        catalogSettled: true,
      })
    ).toEqual({ direction: 'outgoing', decided: true });
  });

  /** Genuinely undecidable — both endpoints admit the page type. Decide, do not wait. */
  it('is decided as outgoing for a type that admits the page type on both sides', () => {
    expect(
      decideDirection({
        section: section({ relationshipProfile: profile({ relationshipType: 'relatedTo' }) }),
        entityTypeId: 'person',
        relationshipTypes: [
          relationshipType({ id: 'relatedTo', sourceTypes: ['person'], targetTypes: ['person'] }),
        ],
        catalogSettled: true,
      })
    ).toEqual({ direction: 'outgoing', decided: true });
  });
});

// The counterpart kinds the empty state names

describe('counterpartTypeSlugs', () => {
  /** The counterpart is whichever endpoint the PAGE entity is not. */
  it('reads the source endpoint for incoming and the target endpoint for outgoing', () => {
    const catalog = [relationshipType({ sourceTypes: ['person'], targetTypes: ['title', 'show'] })];
    expect(counterpartTypeSlugs('performedIn', 'incoming', catalog)).toEqual(['person']);
    expect(counterpartTypeSlugs('performedIn', 'outgoing', catalog)).toEqual(['title', 'show']);
  });

  /** Empty on the wire means UNCONSTRAINED, which is not a list worth naming. */
  it('is empty for an unconstrained endpoint, an unknown type and no catalog', () => {
    expect(
      counterpartTypeSlugs('performedIn', 'incoming', [relationshipType({ sourceTypes: [] })])
    ).toEqual([]);
    expect(counterpartTypeSlugs('castOf', 'incoming', [relationshipType()])).toEqual([]);
    expect(counterpartTypeSlugs('performedIn', 'incoming', undefined)).toEqual([]);
    expect(counterpartTypeSlugs('', 'incoming', [relationshipType()])).toEqual([]);
  });

  /**
   * A paired contract's raw endpoint list is the union across its pairs: `depicts`
   * lists four targets, and a production set's empty "Stands in for" named all four —
   * seen on dev11. Only the pairs that start (or end) at the page's type count, and the
   * section's own `counterpartTypes` narrow further.
   */
  it('names only the far sides the page type pairs with, narrowed by the section', () => {
    const depicts = relationshipType({
      id: 'depicts',
      sourceTypes: ['location', 'person', 'production-set'],
      targetTypes: ['narrative-location', 'character', 'narrative-object'],
      endpointPairs: [
        { source: 'location', target: 'narrative-location', edgeValues: {} },
        { source: 'production-set', target: 'narrative-location', edgeValues: {} },
        { source: 'person', target: 'character', edgeValues: {} },
      ],
    });
    expect(
      counterpartTypeSlugs('depicts', 'outgoing', [depicts], { pageTypeId: 'production-set' })
    ).toEqual(['narrative-location']);
    expect(
      counterpartTypeSlugs('depicts', 'incoming', [depicts], { pageTypeId: 'narrative-location' })
    ).toEqual(['location', 'production-set']);
    expect(
      counterpartTypeSlugs('depicts', 'incoming', [depicts], {
        pageTypeId: 'narrative-location',
        declared: ['production-set'],
      })
    ).toEqual(['production-set']);
    // No page type yet (still loading): the raw list, as before.
    expect(counterpartTypeSlugs('depicts', 'outgoing', [depicts])).toEqual([
      'narrative-location',
      'character',
      'narrative-object',
    ]);
  });

  it('resolves the slugs through the caller label resolver', () => {
    expect(
      counterpartTypeLabels('performedIn', 'incoming', [relationshipType()], (slug) => `L:${slug}`)
    ).toEqual(['L:person']);
  });
});

// Sort

describe('resolveSort', () => {
  it('accepts exactly the two fields the route whitelists', () => {
    expect(SECTION_SORT_FIELDS).toEqual(['createdAt', 'title']);
    expect(resolveSort(profile({ sort: { field: 'createdAt' } }))).toEqual({ sort: 'createdAt' });
    expect(resolveSort(profile({ sort: { field: 'title', direction: 'asc' } }))).toEqual({
      sort: 'title',
      order: 'asc',
    });
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  /**
   * A legal definition sorting a credit list by an edge field would be a 400 that
   * takes the whole section down, so the field is dropped rather than sent.
   *
   * `order` goes with it: applying the author's asc/desc to `createdAt` instead
   * would be a fabricated ordering, not a degrade.
   */
  it('drops an unsortable field ENTIRELY, order included, and warns once', () => {
    const dropped = profile({ sort: { field: 'character', direction: 'asc' } });
    expect(resolveSort(dropped, 'sec-1')).toEqual({});
    resolveSort(dropped, 'sec-1');
    expect(mockLogger.warn).toHaveBeenCalledTimes(1);
    expect(mockLogger.warn.mock.calls[0][1]).toMatchObject({
      sectionId: 'sec-1',
      field: 'character',
      accepted: ['createdAt', 'title'],
    });
  });

  it('sends nothing when the profile states no sort', () => {
    expect(resolveSort(profile())).toEqual({});
    expect(resolveSort(null)).toEqual({});
  });

  it('ignores a direction that is neither asc nor desc', () => {
    expect(
      resolveSort(profile({ sort: { field: 'title', direction: 'sideways' as 'asc' } }))
    ).toEqual({ sort: 'title' });
  });
});

// The renderer + preview size

describe('rendererOf', () => {
  it('defaults to list', () => {
    expect(rendererOf(section({ relationshipProfile: profile() }))).toBe('list');
  });

  it('keeps the two card renderers — the same two the skeleton table branches on', () => {
    expect(rendererOf(section({ relationshipProfile: profile({ renderer: 'cards' }) }))).toBe(
      'cards'
    );
    expect(
      rendererOf(section({ relationshipProfile: profile({ renderer: 'map-linked-cards' }) }))
    ).toBe('map-linked-cards');
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  /**
   * `renderer: 'timeline'` on a `relationship-list` section is LEGAL per the
   * schema, and the timeline visual is the `timeline` component. The honest degrade
   * is a list of the same rows — never nothing.
   */
  it('chips is a real renderer, not a degradation', () => {
    expect(rendererOf(section({ relationshipProfile: profile({ renderer: 'chips' }) }))).toBe(
      'chips'
    );
  });

  it.each(['timeline', 'sequence-strip', 'table'] as const)(
    'degrades %s to the list rather than rendering nothing',
    (renderer) => {
      expect(rendererOf(section({ relationshipProfile: profile({ renderer }) }))).toBe('list');
      expect(mockLogger.warn).toHaveBeenCalledTimes(1);
    }
  );
});

describe('preview sizes', () => {
  /**
   * The rendered row count and the reserved skeleton height have to be driven by
   * ONE number, so the defaults are asserted against the skeleton table itself
   * rather than restated — a change to either side fails here.
   */
  it('match the skeleton table defaults, so heights and row counts cannot diverge', () => {
    expect(RELATIONSHIP_PREVIEW_DEFAULTS.list).toBe(
      SECTION_SKELETONS['relationship-list'].defaultItemCount
    );
    expect(RELATIONSHIP_PREVIEW_DEFAULTS.table).toBe(
      SECTION_SKELETONS['relationship-table'].defaultItemCount
    );
    expect(RELATIONSHIP_PREVIEW_DEFAULTS.cards).toBe(RELATIONSHIP_CARDS_SKELETON.defaultItemCount);
    expect(RELATIONSHIP_PREVIEW_DEFAULTS.chips).toBe(RELATIONSHIP_CHIPS_SKELETON.defaultItemCount);
    expect(RELATIONSHIP_PREVIEW_DEFAULTS['map-linked-cards']).toBe(
      RELATIONSHIP_CARDS_SKELETON.defaultItemCount
    );
  });

  /**
   * `hierarchy-cards` has no preview default, and that is the point: it renders the
   * WHOLE chain, which `context_summary.py` already bounds at `_MAX_ANCESTRY_DEPTH`
   * hops server-side. The entry that used to sit here had no production caller — no
   * `relationshipPreviewSize(section, 'hierarchy-cards')` anywhere — so it existed
   * only to be asserted, and a cap would have been wrong anyway: a truncated
   * ancestry chain is not a shorter version of the same fact.
   */
  it('has no preview kind for hierarchy cards, which cap nothing client-side', () => {
    expect(Object.keys(RELATIONSHIP_PREVIEW_DEFAULTS)).toEqual([
      'list',
      'table',
      'cards',
      'chips',
      'map-linked-cards',
      // The story page's two list renderers (StoryPartsList, StoryProposalsSection).
      'parts',
      'proposals',
    ]);
    // The skeleton table keeps its own default: that is a HEIGHT estimate for the
    // window before the summary lands, not a row cap.
    expect(SECTION_SKELETONS['hierarchy-cards'].defaultItemCount).toBe(3);
  });

  it('reads the authored previewSize through the one reader', () => {
    expect(
      relationshipPreviewSize(
        section({ relationshipProfile: profile({ previewSize: 3 }) }),
        'table'
      )
    ).toBe(3);
  });

  it('reads the bindings fallback the skeleton reader also honours', () => {
    expect(relationshipPreviewSize(section({ bindings: { previewSize: 5 } }), 'list')).toBe(5);
  });

  it('maps a list renderer to its preview kind', () => {
    expect(previewKindOfListRenderer('list')).toBe('list');
    expect(previewKindOfListRenderer('cards')).toBe('cards');
    expect(previewKindOfListRenderer('map-linked-cards')).toBe('cards');
    expect(previewKindOfListRenderer('chips')).toBe('chips');
  });
});

// Edge columns

describe('edgeColumns', () => {
  /**
   * The order is the AUTHOR's. `['role', 'character', 'billing']` is neither
   * alphabetical (`billing, character, role`) nor the order the row's own metadata
   * object carries, so a fallback to either produces a different answer.
   */
  it('preserves authored order, not alphabetical and not the row object order', () => {
    expect(
      edgeColumns(profile({ edgeFields: ['role', 'character', 'billing'] }), humanize)
    ).toEqual([
      { field: 'role', label: 'H:role' },
      { field: 'character', label: 'H:character' },
      { field: 'billing', label: 'H:billing' },
    ]);
  });

  it('is empty when the author named no edge fields', () => {
    expect(edgeColumns(profile(), humanize)).toEqual([]);
    expect(edgeColumns(null, humanize)).toEqual([]);
  });

  it('drops blanks, non-strings and duplicates so a column cannot appear twice', () => {
    expect(
      edgeColumns(
        profile({ edgeFields: ['role', '', 'role', 42 as unknown as string, ' billing '] }),
        humanize
      ).map((column) => column.field)
    ).toEqual(['role', 'billing']);
  });
});

describe('classifyEdgeValue', () => {
  it('reads a full ISO date and datetime as a date', () => {
    expect(classifyEdgeValue('airDate', '2026-03-01')).toEqual({
      kind: 'date',
      parts: ['2026-03-01'],
    });
    expect(classifyEdgeValue('airDate', '2026-03-01T12:30:00Z').kind).toBe('date');
  });

  it('reads an array PAIR of ISO dates as a range', () => {
    expect(classifyEdgeValue('contract', ['2026-01-01', '2026-06-30'])).toEqual({
      kind: 'date-range',
      parts: ['2026-01-01', '2026-06-30'],
    });
  });

  it('reads two ISO dates inside one string as a range', () => {
    expect(classifyEdgeValue('contract', '2026-01-01 — 2026-06-30')).toEqual({
      kind: 'date-range',
      parts: ['2026-01-01', '2026-06-30'],
    });
  });

  it('reads a year pair as a range when the FIELD NAME reads as one', () => {
    expect(classifyEdgeValue('creditRange', '2024–2025')).toEqual({
      kind: 'date-range',
      parts: ['2024', '2025'],
    });
    // The same value under a name that does not read as a range stays a tag —
    // which is what makes the field-name arm observable rather than decorative.
    expect(classifyEdgeValue('note', '2024–2025').kind).toBe('tag');
  });

  /**
   * Both spellings of the dash, because an author types the one on the keyboard.
   * `"2024-2025"` used to render as a `tag` pill while `"2024–2025"` rendered as
   * mono dates — the same fact drawn two different ways depending on which
   * character was reachable.
   */
  it.each([
    ['an en dash', '2024–2025'],
    ['an em dash', '2024—2025'],
    ['a plain ASCII hyphen', '2024-2025'],
    ['a spaced ASCII hyphen', '2024 - 2025'],
    ['a double hyphen', '2024--2025'],
    ['a slash', '2024/2025'],
    ['the word to', '2024 to 2025'],
  ])('reads a year pair joined by %s as a range', (_label, value) => {
    expect(classifyEdgeValue('creditRange', value)).toEqual({
      kind: 'date-range',
      parts: ['2024', '2025'],
    });
  });

  /**
   * The hyphen is safe because both halves still have to be a bare year or a full
   * ISO date. A hyphenated word under a range-named field is not a date range.
   */
  it.each([
    ['co-star', 'co-star'],
    ['first-unit', 'first-unit'],
    ['three hyphenated years', '2024-2025-2026'],
  ])('keeps the hyphenated short string %s a tag', (_label, value) => {
    expect(classifyEdgeValue('creditRange', value).kind).toBe('tag');
  });

  /**
   * The range-name detector was an UNANCHORED substring match, so five ordinary
   * field names read as ranges: `arrangement`, `orange`, `stranger` (all contain
   * "range"), `periodical` ("period") and `spanish` ("span"). Each pairs a value
   * that WOULD have been split, so an unanchored implementation answers
   * `date-range` for every one of these rows.
   */
  it.each([
    ['arrangement', '2024-2025'],
    ['orange', '2024-2025'],
    ['stranger', '2024–2025'],
    ['periodical', '2024-2025'],
    ['spanish', '2024/2025'],
  ])('does not treat the field name %s as a range', (field, value) => {
    expect(classifyEdgeValue(field, value).kind).toBe('tag');
  });

  /** Segment boundaries, not substrings: `_`, `-`, space and camelCase all work. */
  it.each([
    'range',
    'creditRange',
    'credit_range',
    'credit-range',
    'CREDIT RANGE',
    'airPeriod',
    'timeSpan',
    'between',
    'fromTo',
    'from_to',
  ])('treats the field name %s as a range', (field) => {
    expect(classifyEdgeValue(field, '2024-2025').kind).toBe('date-range');
  });

  it('reads short strings, numbers and booleans as tags', () => {
    expect(classifyEdgeValue('role', 'Director').kind).toBe('tag');
    expect(classifyEdgeValue('billing', 3)).toEqual({ kind: 'tag', parts: ['3'] });
    expect(classifyEdgeValue('uncredited', false)).toEqual({ kind: 'tag', parts: ['false'] });
  });

  /**
   * LITERAL lengths on each side of the boundary. Asserting `EDGE_TAG_MAX_LENGTH`
   * against itself made the threshold unpinnable: changing 24 to 200 failed nothing,
   * because both the fixture and the expectation moved with the constant.
   */
  it('reads a 25-character string as text and a 24-character one as a tag', () => {
    const sentence = 'x'.repeat(25);
    expect(classifyEdgeValue('note', sentence)).toEqual({ kind: 'text', parts: [sentence] });
    expect(classifyEdgeValue('note', 'x'.repeat(24)).kind).toBe('tag');
    expect(EDGE_TAG_MAX_LENGTH).toBe(24);
  });

  /**
   * The renderer's precision gate. `formatDate('2024')` parses a bare year as
   * midnight UTC and formats it locally, so a year range rendered as
   * "Dec 31, 2023–Dec 31, 2024" in every negative-offset timezone — a day the payload
   * never stated, in the wrong year. A year part is flagged so it renders verbatim.
   */
  it('flags a bare year part as a year, and a full ISO date as not one', () => {
    expect(isYearOnlyPart('2024')).toBe(true);
    expect(isYearOnlyPart(' 2024 ')).toBe(true);
    expect(isYearOnlyPart('2026-03-01')).toBe(false);
    expect(isYearOnlyPart('2026-03-01T12:30:00Z')).toBe(false);
  });

  /** `[object Object]` in a credit table is the failure this replaces. */
  it.each([
    ['an object', { a: 1 }],
    ['a nested array', [['a'], ['b']]],
    ['a list of three dates', ['2026-01-01', '2026-02-01', '2026-03-01']],
    ['null', null],
    ['undefined', undefined],
    ['a blank string', '   '],
  ])('reports %s as absent, so the cell renders an em-dash', (_label, value) => {
    expect(classifyEdgeValue('anything', value)).toEqual({ kind: 'absent', parts: [] });
  });
});

describe('edgeValueOf', () => {
  it('reads the metadata key EXACTLY as authored (convert_case=False)', () => {
    const target = row({ metadata: { shot_role: 'primary', 'Custom Key': 3 } });
    expect(edgeValueOf(target, 'shot_role')).toEqual({ kind: 'tag', parts: ['primary'] });
    expect(edgeValueOf(target, 'Custom Key')).toEqual({ kind: 'tag', parts: ['3'] });
    // No case juggling: the camelCase spelling is a different key and is absent.
    expect(edgeValueOf(target, 'shotRole').kind).toBe('absent');
  });

  /**
   * A field the author named but this row does not carry: the COLUMN stays (that
   * is `edgeColumns`' job) and the cell is absent.
   */
  it('is absent for an authored field this row does not carry', () => {
    expect(edgeValueOf(row(), 'character')).toEqual({ kind: 'absent', parts: [] });
  });
});

// Rows

describe('row helpers', () => {
  it('flags a tombstoned counterpart', () => {
    expect(isTombstone(row())).toBe(false);
    expect(isTombstone(row({ counterpart: { ...row().counterpart, tombstone: true } }))).toBe(true);
  });

  it('never renders a blank title', () => {
    expect(counterpartTitle(row(), 'Untitled')).toBe('Ada Lovelace');
    expect(
      counterpartTitle(row({ counterpart: { ...row().counterpart, title: '  ' } }), 'Untitled')
    ).toBe('Untitled');
    expect(
      counterpartTitle(row({ counterpart: { ...row().counterpart, title: null } }), 'Untitled')
    ).toBe('Untitled');
  });
});

// The footer

describe('overflowFooter', () => {
  it('shows only when the section total exceeds the preview size', () => {
    expect(overflowFooter(6, 40, 6)).toEqual({ show: true, shown: 6, total: 40 });
    expect(overflowFooter(6, 6, 6).show).toBe(false);
    expect(overflowFooter(2, 2, 6).show).toBe(false);
  });

  it('reports N as what is LOADED and M as the whole section', () => {
    // After expanding: 25 loaded of 40, and the footer still shows because there is
    // more than a preview's worth.
    expect(overflowFooter(25, 40, 6)).toEqual({ show: true, shown: 25, total: 40 });
  });
});

// Hierarchy cards

describe('hierarchyCards', () => {
  const ancestry = [
    {
      relationshipType: 'partOf',
      chain: [
        { entityId: 's1', title: 'Season 1', entityTypeId: 'season', tombstone: false },
        { entityId: 'sh1', title: 'The Show', entityTypeId: 'show', tombstone: false },
      ],
    },
    {
      relationshipType: 'ownedBy',
      chain: [{ entityId: 'o1', title: 'Studio', entityTypeId: 'org', tombstone: false }],
    },
  ];

  /**
   * The chain arrives nearest-parent-first and the breadcrumb reads root-first, so
   * the cards are REVERSED to match it. The fixture has two ancestors with distinct
   * titles, so an unreversed implementation answers the other order.
   */
  it('renders the section type chain in the breadcrumb order (root first)', () => {
    expect(hierarchyCards(ancestry, 'partOf', 'Untitled').map((card) => card.label)).toEqual([
      'The Show',
      'Season 1',
    ]);
  });

  it('selects by the section relationship type, not the first chain', () => {
    expect(hierarchyCards(ancestry, 'ownedBy', 'Untitled').map((card) => card.entityId)).toEqual([
      'o1',
    ]);
  });

  it('is empty for an unbound section and for a type with no chain', () => {
    expect(hierarchyCards(ancestry, null, 'Untitled')).toEqual([]);
    expect(hierarchyCards(ancestry, 'castOf', 'Untitled')).toEqual([]);
    expect(hierarchyCards(undefined, 'partOf', 'Untitled')).toEqual([]);
  });

  it('carries the tombstone flag and the untitled fallback through', () => {
    const cards = hierarchyCards(
      [
        {
          relationshipType: 'partOf',
          chain: [{ entityId: 's1', title: null, entityTypeId: null, tombstone: true }],
        },
      ],
      'partOf',
      'Untitled'
    );
    expect(cards).toEqual([
      {
        key: 's1-0',
        entityId: 's1',
        label: 'Untitled',
        entityTypeId: null,
        isTombstone: true,
      },
    ]);
  });

  it('keys by position so a repeated id across a chain cannot collide', () => {
    const cards = hierarchyCards(
      [
        {
          relationshipType: 'partOf',
          chain: [
            { entityId: 'x', title: 'A', entityTypeId: null, tombstone: false },
            { entityId: 'x', title: 'B', entityTypeId: null, tombstone: false },
          ],
        },
      ],
      'partOf',
      'Untitled'
    );
    expect(new Set(cards.map((card) => card.key)).size).toBe(2);
  });
});

// The sequence convention

describe('SEQUENCE_STRIP_DIRECTIONS', () => {
  /**
   * The whole "sequential prev/next contract": the OUTGOING edge is `next`, the
   * INCOMING edge is `prev`. No ordinal, no sibling lookup, no contract change.
   */
  it('maps prev to the incoming edge and next to the outgoing one', () => {
    expect(SEQUENCE_STRIP_DIRECTIONS).toEqual({ prev: 'incoming', next: 'outgoing' });
  });
});

describe('counterpartCardModel', () => {
  const identity = {
    slug: 'person',
    label: 'Person',
    icon: 'user',
    isKnown: true,
    presentation: null,
    sourceSchemaId: null,
  };

  const rowWith = (counterpart: Record<string, unknown>) =>
    ({
      relationshipId: 'rel-1',
      relationshipType: 'has-participant',
      direction: 'outgoing',
      counterpart: {
        entityId: 'e-1',
        title: 'Marisa Holt',
        entityTypeId: 'person',
        tombstone: false,
        ...counterpart,
      },
      metadata: {},
    }) as never;

  it('cues the card from the COUNTERPART own primary-asset edge', () => {
    const model = counterpartCardModel(
      rowWith({
        thumbnailAssetType: 'video',
        thumbnailAssetId: 'a-1',
        primaryAssetEdge: {
          relationshipId: 'r',
          relationshipType: 'has-participant',
          startTime: '00:00:43.829',
        },
      }),
      identity,
      'Untitled'
    );

    expect(model.art).toEqual({ kind: 'video', assetId: 'a-1', cueSeconds: 43.829 });
  });

  it('does NOT cue from this row own metadata, which is a different claim', () => {
    // The row's startTime says where the counterpart sits inside the PAGE entity's asset.
    const model = counterpartCardModel(
      rowWith({ thumbnailAssetType: 'video', thumbnailAssetId: 'a-1' }),
      identity,
      'Untitled'
    );

    expect(model.art).toEqual({ kind: 'video', assetId: 'a-1' });
  });

  it('leaves the two fields a counterpart snapshot cannot carry empty', () => {
    const model = counterpartCardModel(rowWith({}), identity, 'Untitled');

    expect(model.columns).toEqual([]);
    expect(model.verification).toBeNull();
    expect(model.title).toBe('Marisa Holt');
  });
});

describe('counterpartSubtitle', () => {
  it('drops a subtitle that only restates the analysis status the badge shows', () => {
    // A story's subtitle field is `analysisStatus`, so the row read "Final" then "final".
    expect(counterpartSubtitle({ subtitle: 'final', analysisStatus: 'final' })).toBeNull();
    expect(counterpartSubtitle({ subtitle: ' Live ', analysisStatus: 'live' })).toBeNull();
    expect(
      counterpartSubtitle({ subtitle: 'final', metadata: { story: { analysisStatus: 'final' } } })
    ).toBeNull();
  });

  it('keeps every other subtitle', () => {
    expect(counterpartSubtitle({ subtitle: 'Senator', analysisStatus: 'final' })).toBe('Senator');
    // No status on the counterpart: the word is just a word.
    expect(counterpartSubtitle({ subtitle: 'final' })).toBe('final');
    // A status that differs from the subtitle is not a restatement.
    expect(counterpartSubtitle({ subtitle: 'final', analysisStatus: 'live' })).toBe('final');
  });

  it('answers null for a missing or empty subtitle', () => {
    expect(counterpartSubtitle({ subtitle: null })).toBeNull();
    expect(counterpartSubtitle({ subtitle: '' })).toBeNull();
    expect(counterpartSubtitle({})).toBeNull();
  });
});
