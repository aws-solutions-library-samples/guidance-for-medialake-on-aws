/**
 * The layout algebra — the cheapest high-value surface in the
 * renderer, so it is tested as a table rather than through the DOM.
 *
 * What these rows protect, in order of how expensive the bug would be:
 *
 * 1. **Nothing configured is ever dropped.** Two malformed-but-accepted shapes
 *    exist (a dangling `placement.group`, a `{rail: true}` in a `stacked` view) and
 *    both must render *somewhere* with a logged warning.
 * 2. **Band order == document order == chip order**, driven by `groups[]` order and
 *    definition order, never by placement order.
 * 3. **`placement.span` beats `style.span`** — the contract admits both.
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
  contentSectionOrder,
  isContentRegionEmpty,
  isRailPlacement,
  partitionSections,
  resolveArrangement,
  shouldRenderJumpBar,
  spanOf,
  zoneOf,
  zoneRows,
} from '../layout';
import type { ViewGroup, ViewSectionDefinition } from '../types';

function section(
  id: string,
  overrides: Partial<ViewSectionDefinition> = {}
): ViewSectionDefinition {
  return { id, component: 'metadata-table', ...overrides };
}

const GROUPS: ViewGroup[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'related', label: 'Related entities', chipLabel: 'Related' },
];

const ids = (sections: readonly ViewSectionDefinition[]) => sections.map((s) => s.id);

beforeEach(() => {
  vi.clearAllMocks();
});

describe('resolveArrangement', () => {
  /**
   * The contract's `default: "rail"` is a JSON-Schema annotation. No validator in
   * this stack applies defaults, so a body that omits `arrangement` arrives
   * `undefined` and the renderer has to default it itself.
   */
  it('defaults to rail when the body omits arrangement', () => {
    expect(resolveArrangement({ schemaVersion: '1', entityTypeId: 'person' })).toBe('rail');
    expect(resolveArrangement(null)).toBe('rail');
    expect(resolveArrangement(undefined)).toBe('rail');
  });

  it('uses the wire vocabulary, not A/B', () => {
    expect(
      resolveArrangement({ schemaVersion: '1', entityTypeId: 'location', arrangement: 'stacked' })
    ).toBe('stacked');
  });
});

describe('partitionSections — rail', () => {
  it('routes {rail: true} placements to the rail in a rail view', () => {
    const result = partitionSections(
      [
        section('rail-meta', { placement: { rail: true } }),
        section('body', { placement: { group: 'overview' } }),
      ],
      GROUPS,
      'rail'
    );
    expect(ids(result.rail)).toEqual(['rail-meta']);
    expect(ids(result.bands[0].sections)).toEqual(['body']);
    expect(result.leading).toEqual([]);
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  /**
   * Rail assignments are "inert but persisted" in a stacked view (EXPERIENCE → the
   * grouping model). Dropping the section would delete configured content — the one
   * thing this renderer may not do — so it renders LEADING in the content region.
   */
  it('renders an inert rail placement as a LEADING content block in a stacked view, never drops it', () => {
    const result = partitionSections(
      [
        section('inert', { placement: { rail: true } }),
        section('body', { placement: { group: 'overview' } }),
      ],
      GROUPS,
      'stacked'
    );
    expect(result.rail).toEqual([]);
    expect(ids(result.leading)).toEqual(['inert']);
    expect(contentSectionOrder(result).map((s) => s.id)).toEqual(['inert', 'body']);

    const warning = mockLogger.warn.mock.calls.find(([message]) =>
      String(message).includes('rail placement in a stacked view is inert')
    );
    expect(warning?.[1]).toMatchObject({ sectionIds: ['inert'] });
  });
});

describe('partitionSections — bands', () => {
  it('emits one band per groups[] entry, in groups[] order, members in definition order', () => {
    const result = partitionSections(
      [
        // Deliberately authored "related first" to prove placement order does not
        // decide band order — `groups[]` does.
        section('r1', { placement: { group: 'related' } }),
        section('o1', { placement: { group: 'overview' } }),
        section('r2', { placement: { group: 'related' } }),
        section('o2', { placement: { group: 'overview' } }),
      ],
      GROUPS,
      'rail'
    );
    expect(result.bands.map((band) => band.group.id)).toEqual(['overview', 'related']);
    expect(ids(result.bands[0].sections)).toEqual(['o1', 'o2']);
    expect(ids(result.bands[1].sections)).toEqual(['r1', 'r2']);
  });

  it('band order IS document order IS chip order', () => {
    const result = partitionSections(
      [
        section('r1', { placement: { group: 'related' } }),
        section('o1', { placement: { group: 'overview' } }),
      ],
      GROUPS,
      'rail'
    );
    expect(contentSectionOrder(result).map((s) => s.id)).toEqual(['o1', 'r1']);
  });

  /**
   * "At runtime an empty group renders nothing" (EXPERIENCE → Builder groups). It is
   * also how the rule "all-hidden group drops its chrome" falls out for free —
   * `visibleSections()` upstream already removed the hidden members.
   */
  it('emits no band for a group with zero visible members', () => {
    const result = partitionSections(
      [section('o1', { placement: { group: 'overview' } })],
      GROUPS,
      'rail'
    );
    expect(result.bands.map((band) => band.group.id)).toEqual(['overview']);
  });

  it('ignores a duplicate group id rather than merging two bands', () => {
    const result = partitionSections(
      [section('o1', { placement: { group: 'overview' } })],
      [GROUPS[0], { id: 'overview', label: 'Overview again' }],
      'rail'
    );
    expect(result.bands).toHaveLength(1);
    expect(result.bands[0].group.label).toBe('Overview');
  });
});

describe('partitionSections — ungrouped', () => {
  it('puts placement-less sections in the trailing flow, in definition order', () => {
    const result = partitionSections([section('a'), section('b')], GROUPS, 'rail');
    expect(ids(result.ungrouped)).toEqual(['a', 'b']);
    expect(result.bands).toEqual([]);
  });

  /**
   * The schema calls all-or-nothing grouping "a semantic rule" and enforces no
   * referential integrity, so the API accepts a placement naming a group
   * that does not exist. It renders TRAILING so a semantically-invalid leftover
   * never pushes the authored composition down the page.
   */
  it('renders a dangling group reference in the trailing flow, and logs it', () => {
    const result = partitionSections(
      [
        section('ghost', { placement: { group: 'does-not-exist' } }),
        section('o1', { placement: { group: 'overview' } }),
      ],
      GROUPS,
      'rail'
    );
    expect(ids(result.ungrouped)).toEqual(['ghost']);
    expect(contentSectionOrder(result).map((s) => s.id)).toEqual(['o1', 'ghost']);

    const warning = mockLogger.warn.mock.calls.find(([message]) =>
      String(message).includes('undeclared group')
    );
    expect(warning?.[1]).toMatchObject({
      sectionIds: ['ghost'],
      declaredGroupIds: ['overview', 'related'],
    });
  });

  it('stays quiet when the definition is well formed', () => {
    partitionSections([section('o1', { placement: { group: 'overview' } })], GROUPS, 'rail');
    expect(mockLogger.warn).not.toHaveBeenCalled();
  });

  /** Groupless is the Location reference: no bar, no bands, one flow. */
  it('is groupless when groups are absent', () => {
    const result = partitionSections([section('a'), section('b')], undefined, 'stacked');
    expect(result.bands).toEqual([]);
    expect(shouldRenderJumpBar(result.bands)).toBe(false);
    expect(ids(result.ungrouped)).toEqual(['a', 'b']);
  });
});

describe('shouldRenderJumpBar', () => {
  it.each([
    [0, false],
    [1, false],
    [2, true],
    [3, true],
  ])('%i groups with visible members → bar %s', (count, expected) => {
    const bands = Array.from({ length: count }, (_unused, index) => ({
      group: { id: `g${index}`, label: `G${index}` },
      sections: [section(`s${index}`)],
    }));
    expect(shouldRenderJumpBar(bands)).toBe(expected);
  });
});

describe('zoneOf / spanOf', () => {
  it('defaults the zone to a — the left column, where A→B migration parks everything', () => {
    expect(zoneOf(section('x', { placement: { group: 'overview' } }))).toBe('a');
    expect(zoneOf(section('x'))).toBe('a');
    expect(zoneOf(section('x', { placement: { group: 'overview', zone: 'b' } }))).toBe('b');
  });

  it('defaults the span to 1', () => {
    expect(spanOf(section('x'))).toBe(1);
    expect(spanOf(section('x', { placement: { group: 'overview' } }))).toBe(1);
  });

  /**
   * Both channels exist in the contract and the inspector offers the control in
   * both its Layout group and its Style tab, so a definition CAN carry two
   * different answers. Placement wins: it is the layout channel, and the schema's
   * `oneOf` binds `span` to the very zone it spans.
   */
  it('placement.span beats style.span', () => {
    expect(
      spanOf(section('x', { placement: { group: 'overview', span: 2 }, style: { span: 1 } }))
    ).toBe(2);
    expect(
      spanOf(section('x', { placement: { group: 'overview', span: 1 }, style: { span: 2 } }))
    ).toBe(1);
  });

  it('falls back to style.span when placement does not state one', () => {
    expect(spanOf(section('x', { placement: { group: 'overview' }, style: { span: 2 } }))).toBe(2);
    expect(spanOf(section('x', { style: { span: 2 } }))).toBe(2);
  });
});

describe('zoneRows', () => {
  it('splits span-1 sections into a two-column zone row', () => {
    const rows = zoneRows([
      section('a1', { placement: { group: 'g', zone: 'a' } }),
      section('b1', { placement: { group: 'g', zone: 'b' } }),
      section('a2', { placement: { group: 'g', zone: 'a' } }),
    ]);
    expect(rows).toHaveLength(1);
    expect(rows[0].kind).toBe('zones');
    if (rows[0].kind !== 'zones') throw new Error('expected a zones row');
    expect(ids(rows[0].a)).toEqual(['a1', 'a2']);
    expect(ids(rows[0].b)).toEqual(['b1']);
  });

  /** One populated zone → the caller renders a single column (the zone collapse). */
  it('leaves zone b empty when nothing is placed there', () => {
    const rows = zoneRows([section('a1', { placement: { group: 'g' } })]);
    if (rows[0].kind !== 'zones') throw new Error('expected a zones row');
    expect(rows[0].b).toEqual([]);
  });

  /**
   * The symmetric case, asserted rather than claimed. The layout rule names the all-hidden
   * zone; everything landing in zone `b` has to reflow the same way, because
   * rendering an empty LEFT column would be exactly the dead chrome the layout rule removes.
   * `ContentRegion`'s `collapsed = a.length === 0 || b.length === 0` is what makes
   * both directions true — this row pins the `a` half of that `||`.
   */
  it('leaves zone a empty when everything is placed in zone b', () => {
    const rows = zoneRows([
      section('b1', { placement: { group: 'g', zone: 'b' } }),
      section('b2', { placement: { group: 'g', zone: 'b' } }),
    ]);
    expect(rows).toHaveLength(1);
    if (rows[0].kind !== 'zones') throw new Error('expected a zones row');
    expect(rows[0].a).toEqual([]);
    expect(ids(rows[0].b)).toEqual(['b1', 'b2']);
  });

  it('breaks the flow at a span-2 section, preserving definition order', () => {
    const rows = zoneRows([
      section('a1', { placement: { group: 'g', zone: 'a' } }),
      section('wide', { placement: { group: 'g', span: 2 } }),
      section('b1', { placement: { group: 'g', zone: 'b' } }),
    ]);
    expect(rows.map((row) => row.kind)).toEqual(['zones', 'full', 'zones']);
    if (rows[1].kind !== 'full') throw new Error('expected a full row');
    expect(ids(rows[1].sections)).toEqual(['wide']);
  });

  it('collects consecutive span-2 sections into one full-width row', () => {
    const rows = zoneRows([
      section('w1', { placement: { group: 'g', span: 2 } }),
      section('w2', { style: { span: 2 } }),
    ]);
    expect(rows).toHaveLength(1);
    if (rows[0].kind !== 'full') throw new Error('expected a full row');
    expect(ids(rows[0].sections)).toEqual(['w1', 'w2']);
  });

  it('returns no rows for no sections', () => {
    expect(zoneRows([])).toEqual([]);
  });
});

describe('isRailPlacement / isContentRegionEmpty', () => {
  it('recognises a rail placement', () => {
    expect(isRailPlacement({ rail: true })).toBe(true);
    expect(isRailPlacement({ group: 'overview' })).toBe(false);
    expect(isRailPlacement(undefined)).toBe(false);
  });

  /** A populated rail with zero content sections is NOT an empty page. */
  it('reports an empty content region while the rail is populated', () => {
    const result = partitionSections(
      [section('rail-only', { placement: { rail: true } })],
      GROUPS,
      'rail'
    );
    expect(isContentRegionEmpty(result)).toBe(true);
    expect(result.rail).toHaveLength(1);
  });

  it('reports a non-empty content region when anything lands in it', () => {
    const result = partitionSections([section('a')], GROUPS, 'rail');
    expect(isContentRegionEmpty(result)).toBe(false);
  });
});
