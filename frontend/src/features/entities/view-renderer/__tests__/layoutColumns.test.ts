/**
 * Column presets, the third zone and wider spans: the pure layout model.
 *
 * The first block pins the contract that matters most: a design written before presets
 * existed lays out EXACTLY as it did. The expected rows are written out by hand from what the
 * previous `zoneRows` returned, not computed by the new code.
 */

import { describe, expect, it } from 'vitest';
import {
  COLUMN_PRESETS,
  columnCount,
  columnsOf,
  effectiveSpan,
  effectiveZone,
  resolveRegionColumns,
  zoneRows,
  zonesOf,
} from '../layout';
import type { ViewColumns, ViewSectionDefinition } from '../types';

const place = (
  id: string,
  placement: Record<string, unknown> = {},
  extra: Partial<ViewSectionDefinition> = {}
): ViewSectionDefinition => ({
  id,
  component: 'metadata-table',
  placement: placement as ViewSectionDefinition['placement'],
  ...extra,
});

const ids = (sections: readonly ViewSectionDefinition[] | undefined) =>
  (sections ?? []).map((s) => s.id);

/** Rows reduced to ids, so an expectation reads as the layout it describes. */
function shape(rows: ReturnType<typeof zoneRows>) {
  return rows.map((row) => {
    if (row.kind === 'full') return { full: ids(row.sections) };
    if (row.kind === 'span') {
      return {
        span: row.section.id,
        start: row.start,
        free: row.freeZone,
        rest: ids(row.rest),
      };
    }
    return { a: ids(row.a), b: ids(row.b), ...(row.c ? { c: ids(row.c) } : {}) };
  });
}

describe('a design written before presets existed lays out exactly as before', () => {
  const PRE_CHANGE = [
    place('lead', { zone: 'a', span: 2 }),
    place('a1', { zone: 'a' }),
    place('b1', { zone: 'b' }),
    place('a2'),
    place('wide', {}, { style: { span: 2 } }),
    place('b2', { zone: 'b' }),
    place('only-a', { zone: 'a' }),
  ];

  it('produces the rows the old zoneRows produced, with no `c` key', () => {
    const rows = zoneRows(PRE_CHANGE);
    expect(rows).toEqual([
      { kind: 'full', sections: [PRE_CHANGE[0]] },
      { kind: 'zones', a: [PRE_CHANGE[1], PRE_CHANGE[3]], b: [PRE_CHANGE[2]] },
      { kind: 'full', sections: [PRE_CHANGE[4]] },
      { kind: 'zones', a: [PRE_CHANGE[6]], b: [PRE_CHANGE[5]] },
    ]);
    for (const row of rows) expect(row).not.toHaveProperty('c');
  });

  it('is the same with the default preset spelled out', () => {
    expect(zoneRows(PRE_CHANGE, 'two')).toEqual(zoneRows(PRE_CHANGE));
  });

  it('keeps a stacked region two-column and a rail region with no zone or span single', () => {
    expect(resolveRegionColumns(PRE_CHANGE, undefined, 'stacked')).toBe('two');
    expect(resolveRegionColumns(PRE_CHANGE, undefined, 'rail')).toBe('two');
    const plain = [place('x'), place('y', { group: 'g' })];
    expect(resolveRegionColumns(plain, undefined, 'stacked')).toBe('two');
    expect(resolveRegionColumns(plain, undefined, 'rail')).toBe('one');
  });
});

describe('the presets', () => {
  it('names five, with the zones and column count each draws', () => {
    expect([...COLUMN_PRESETS]).toEqual(['one', 'two', 'three', 'wide-left', 'wide-right']);
    const table: Record<ViewColumns, [string[], number]> = {
      one: [['a'], 1],
      two: [['a', 'b'], 2],
      three: [['a', 'b', 'c'], 3],
      'wide-left': [['a', 'b'], 2],
      'wide-right': [['a', 'b'], 2],
    };
    for (const preset of COLUMN_PRESETS) {
      expect([...zonesOf(preset)]).toEqual(table[preset][0]);
      expect(columnCount(preset)).toBe(table[preset][1]);
    }
  });

  it('defaults an absent or unknown preset to two', () => {
    expect(columnsOf(undefined)).toBe('two');
    expect(columnsOf(null)).toBe('two');
    expect(columnsOf('nonsense' as ViewColumns)).toBe('two');
    expect(columnsOf('three')).toBe('three');
  });

  it('one: every section is full width, in definition order, in one container', () => {
    const rows = zoneRows(
      [place('a', { zone: 'a' }), place('b', { zone: 'b' }), place('c')],
      'one'
    );
    expect(shape(rows)).toEqual([{ full: ['a', 'b', 'c'] }]);
  });

  it('two, wide-left and wide-right lay zones out identically (only the template differs)', () => {
    const flow = [place('a1'), place('b1', { zone: 'b' }), place('a2')];
    expect(shape(zoneRows(flow, 'wide-left'))).toEqual(shape(zoneRows(flow, 'two')));
    expect(shape(zoneRows(flow, 'wide-right'))).toEqual(shape(zoneRows(flow, 'two')));
  });

  it('three: three independent stacks in one row', () => {
    const rows = zoneRows(
      [place('a1'), place('c1', { zone: 'c' }), place('b1', { zone: 'b' }), place('a2')],
      'three'
    );
    expect(shape(rows)).toEqual([{ a: ['a1', 'a2'], b: ['b1'], c: ['c1'] }]);
  });
});

describe('zone fallback', () => {
  it('draws a zone the preset lacks in the last zone it has, keeping the authored zone', () => {
    const c = place('c', { zone: 'c' });
    expect(effectiveZone(c, 'three')).toBe('c');
    expect(effectiveZone(c, 'two')).toBe('b');
    expect(effectiveZone(c, 'wide-right')).toBe('b');
    expect(effectiveZone(c, 'one')).toBe('a');
    expect(effectiveZone(place('b', { zone: 'b' }), 'one')).toBe('a');
    expect(effectiveZone(place('none'), 'three')).toBe('a');
    // The document is never rewritten.
    expect((c.placement as { zone: string }).zone).toBe('c');
  });

  it('keeps authored order inside the zone it falls back to', () => {
    const rows = zoneRows(
      [place('b1', { zone: 'b' }), place('c1', { zone: 'c' }), place('b2', { zone: 'b' })],
      'two'
    );
    expect(shape(rows)).toEqual([{ a: [], b: ['b1', 'c1', 'b2'] }]);
  });
});

describe('span clamping', () => {
  it('clamps a span to the preset column count', () => {
    const three = place('s3', { span: 3 });
    expect(effectiveSpan(three, 'three')).toBe(3);
    expect(effectiveSpan(three, 'two')).toBe(2);
    expect(effectiveSpan(three, 'wide-left')).toBe(2);
    expect(effectiveSpan(three, 'one')).toBe(1);
    expect(effectiveSpan(place('s2', { span: 2 }), 'one')).toBe(1);
  });

  it('treats a span of 3 under two columns as full width, like span 2', () => {
    const rows = zoneRows([place('a1'), place('w', { span: 3 }), place('b1', { zone: 'b' })]);
    expect(shape(rows)).toEqual([{ a: ['a1'], b: [] }, { full: ['w'] }, { a: [], b: ['b1'] }]);
  });

  it('still reads style.span when placement states none', () => {
    expect(effectiveSpan(place('s', {}, { style: { span: 3 } }), 'three')).toBe(3);
  });
});

describe('spans under three columns', () => {
  it('span 3 is full width and breaks the stacks like span 2 does today', () => {
    const rows = zoneRows(
      [
        place('a1'),
        place('b1', { zone: 'b' }),
        place('all', { span: 3 }),
        place('c1', { zone: 'c' }),
      ],
      'three'
    );
    expect(shape(rows)).toEqual([
      { a: ['a1'], b: ['b1'], c: [] },
      { full: ['all'] },
      { a: [], b: [], c: ['c1'] },
    ]);
  });

  it('span 2 in zone a takes columns 1-2 and leaves zone c free', () => {
    const rows = zoneRows([place('w', { zone: 'a', span: 2 })], 'three');
    expect(shape(rows)).toEqual([{ span: 'w', start: 1, free: 'c', rest: [] }]);
  });

  it('span 2 in zone b takes columns 2-3 and leaves zone a free', () => {
    const rows = zoneRows([place('w', { zone: 'b', span: 2 })], 'three');
    expect(shape(rows)).toEqual([{ span: 'w', start: 2, free: 'a', rest: [] }]);
  });

  it('span 2 in zone c clamps to the start of zone a', () => {
    const rows = zoneRows([place('w', { zone: 'c', span: 2 })], 'three');
    expect(shape(rows)).toEqual([{ span: 'w', start: 1, free: 'c', rest: [] }]);
  });

  it('puts the free-zone sections that follow beside the spanning one, the rest below', () => {
    const rows = zoneRows(
      [
        place('w', { zone: 'a', span: 2 }),
        place('c1', { zone: 'c' }),
        place('a1', { zone: 'a' }),
        place('c2', { zone: 'c' }),
        place('b1', { zone: 'b' }),
      ],
      'three'
    );
    expect(shape(rows)).toEqual([
      { span: 'w', start: 1, free: 'c', rest: ['c1', 'c2'] },
      { a: ['a1'], b: ['b1'], c: [] },
    ]);
  });

  it('closes the free column at the next spanning section', () => {
    const rows = zoneRows(
      [
        place('w1', { zone: 'a', span: 2 }),
        place('c1', { zone: 'c' }),
        place('w2', { zone: 'b', span: 2 }),
        place('c2', { zone: 'c' }),
        place('a1', { zone: 'a' }),
      ],
      'three'
    );
    expect(shape(rows)).toEqual([
      { span: 'w1', start: 1, free: 'c', rest: ['c1'] },
      { span: 'w2', start: 2, free: 'a', rest: ['a1'] },
      { a: [], b: [], c: ['c2'] },
    ]);
  });

  it('keeps document order across the segmentation', () => {
    const flow = [
      place('x1', { zone: 'b' }),
      place('w', { zone: 'a', span: 2 }),
      place('c1', { zone: 'c' }),
      place('y1', { zone: 'b' }),
    ];
    const rows = zoneRows(flow, 'three');
    const order = rows.flatMap((row) => {
      if (row.kind === 'full') return ids(row.sections);
      if (row.kind === 'span') return [row.section.id, ...ids(row.rest)];
      return [...ids(row.a), ...ids(row.b), ...ids(row.c)];
    });
    expect(order).toEqual(['x1', 'w', 'c1', 'y1']);
  });
});

describe('the rail arrangement content region', () => {
  const plain = [place('x'), place('y')];

  it('stays one column when nothing in the region states a zone or span and no preset is set', () => {
    expect(resolveRegionColumns(plain, undefined, 'rail')).toBe('one');
  });

  it('does not read style.span as stating a layout (a rail view ignored it)', () => {
    expect(resolveRegionColumns([place('x', {}, { style: { span: 2 } })], undefined, 'rail')).toBe(
      'one'
    );
  });

  it('opts in when any section states a zone or a span', () => {
    expect(resolveRegionColumns([...plain, place('z', { zone: 'b' })], undefined, 'rail')).toBe(
      'two'
    );
    expect(resolveRegionColumns([...plain, place('z', { span: 2 })], undefined, 'rail')).toBe(
      'two'
    );
  });

  it('opts in with an explicit preset, whatever the sections say', () => {
    expect(resolveRegionColumns(plain, 'three', 'rail')).toBe('three');
    expect(resolveRegionColumns(plain, 'one', 'rail')).toBe('one');
  });

  it('never changes a stacked region: the preset, else two', () => {
    expect(resolveRegionColumns(plain, undefined, 'stacked')).toBe('two');
    expect(resolveRegionColumns(plain, 'wide-left', 'stacked')).toBe('wide-left');
  });
});
