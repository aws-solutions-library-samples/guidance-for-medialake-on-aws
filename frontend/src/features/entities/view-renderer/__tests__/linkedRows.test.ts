/**
 * The linked-row model: edge periods and the brush rule, the
 * category field and its colour, and the legend — the facts the map, the timeline and the
 * relationship list must AGREE on.
 */

import { describe, expect, it } from 'vitest';
import { EV_CATEGORY_COUNT } from '@/config/theme-resolver';
import type { RelationshipSectionRow } from '../../api';
import {
  CATEGORY_BAR_CLASS,
  CATEGORY_RING_CLASS,
  CATEGORY_SLOT_COUNT,
  CATEGORY_SWATCH_CLASS,
  brushOfPeriod,
  categoryFieldOf,
  categoryLegendOf,
  categorySlotOf,
  edgePeriodOf,
  edgeValueLabel,
  isOutsideBrush,
  periodOutsideBrush,
} from '../linking/linkedRows';
import type { ViewRelationshipProfile } from '../types';

function row(
  id: string,
  metadata: Record<string, unknown>,
  counterpart: Partial<RelationshipSectionRow['counterpart']> = {}
): RelationshipSectionRow {
  return {
    relationshipId: `rel-${id}`,
    relationshipType: 'depicts',
    direction: 'incoming',
    counterpart: {
      entityId: `loc-${id}`,
      title: `Place ${id}`,
      entityTypeId: 'location',
      tombstone: false,
      ...counterpart,
    },
    metadata,
  };
}

const profile = (edgeFields: string[]): ViewRelationshipProfile => ({
  relationshipType: 'depicts',
  edgeFields,
});

const at = (iso: string) => Date.parse(iso);

describe('edgePeriodOf', () => {
  it('reads startDate → endDate as a period', () => {
    expect(edgePeriodOf(row('a', { startDate: '2009-01-01', endDate: '2017-06-30' }))).toEqual({
      start: at('2009-01-01'),
      end: at('2017-06-30'),
      startIso: '2009-01-01',
      endIso: '2017-06-30',
    });
  });

  it('normalises a reversed pair rather than dropping real dates', () => {
    const period = edgePeriodOf(row('a', { startDate: '2017-01-01', endDate: '2009-01-01' }));
    expect(period.start).toBe(at('2009-01-01'));
    expect(period.end).toBe(at('2017-01-01'));
  });

  it('keeps a one-date edge as an instant and an undated edge as no period', () => {
    expect(edgePeriodOf(row('a', { startDate: '2021-05-01' }))).toMatchObject({
      start: at('2021-05-01'),
      end: null,
    });
    expect(edgePeriodOf(row('a', { note: 'no dates' }))).toMatchObject({ start: null, end: null });
    // A bare year is not a date (a year is a span — `classifyTimeValue`'s rule).
    expect(edgePeriodOf(row('a', { startDate: '2021' }))).toMatchObject({ start: null });
  });
});

describe('the brush rule', () => {
  const brush = { start: at('2014-01-01'), end: at('2016-12-31') };

  it('a period is outside only when it lies WHOLLY outside the brush', () => {
    const early = edgePeriodOf(row('a', { startDate: '2001-01-01', endDate: '2003-12-31' }));
    const overlapping = edgePeriodOf(row('b', { startDate: '2009-01-01', endDate: '2015-01-01' }));
    const instantInside = edgePeriodOf(row('c', { endDate: '2015-06-01' }));
    expect(periodOutsideBrush(early, brush)).toBe(true);
    expect(periodOutsideBrush(overlapping, brush)).toBe(false);
    expect(periodOutsideBrush(instantInside, brush)).toBe(false);
  });

  it('never calls an UNDATED edge outside — it carries no claim to compare', () => {
    expect(periodOutsideBrush(edgePeriodOf(row('a', {})), brush)).toBe(false);
  });

  it('dims a counterpart only when EVERY one of its edges is outside', () => {
    // Used 2001–2003 and again in 2015: inside a 2014–2016 brush.
    const twice = [
      edgePeriodOf(row('a', { startDate: '2001-01-01', endDate: '2003-01-01' })),
      edgePeriodOf(row('a', { startDate: '2015-01-01', endDate: '2015-06-01' })),
    ];
    expect(isOutsideBrush(twice, brush)).toBe(false);
    expect(isOutsideBrush(twice.slice(0, 1), brush)).toBe(true);
    expect(isOutsideBrush(twice, null)).toBe(false);
    expect(isOutsideBrush([], brush)).toBe(false);
  });

  it('a bar brushes its own span; an instant brushes itself; undated brushes nothing', () => {
    expect(
      brushOfPeriod(edgePeriodOf(row('a', { startDate: '2014-01-01', endDate: '2016-12-31' })))
    ).toEqual(brush);
    expect(brushOfPeriod(edgePeriodOf(row('a', { startDate: '2015-01-01' })))).toEqual({
      start: at('2015-01-01'),
      end: at('2015-01-01'),
    });
    expect(brushOfPeriod(edgePeriodOf(row('a', {})))).toBeNull();
  });
});

describe('categoryFieldOf', () => {
  const rows = [
    row('a', { note: 'Porch', depictionScope: 'exterior', role: 'lead' }),
    row('b', {
      note: 'Kitchen set, rebuilt per film',
      depictionScope: 'interior',
      role: 'stand_in',
    }),
  ];

  it('prefers a KNOWN closed vocabulary in authored order — depictionScope', () => {
    expect(categoryFieldOf(profile(['note', 'depictionScope', 'startDate']), rows)).toBe(
      'depictionScope'
    );
  });

  it('falls back to a slug-shaped field, never a free-text or date one', () => {
    // `note` is a free-text name (and here a sentence); `startDate` holds dates.
    expect(categoryFieldOf(profile(['note', 'startDate', 'role']), rows)).toBe('role');
    expect(categoryFieldOf(profile(['note', 'startDate']), rows)).toBeNull();
    expect(categoryFieldOf(null, rows)).toBeNull();
  });
});

describe('categorySlotOf — the ONE category → colour function', () => {
  it('gives a known vocabulary its declared slots, so exterior/interior/full never collide', () => {
    expect(categorySlotOf('depictionScope', 'exterior')).toBe(1);
    expect(categorySlotOf('depictionScope', 'interior')).toBe(2);
    expect(categorySlotOf('depictionScope', 'establishing')).toBe(3);
    expect(categorySlotOf('depictionScope', 'aerial')).toBe(4);
    expect(categorySlotOf('depictionScope', 'full')).toBe(5);
  });

  it('hashes any other value deterministically into the ramp', () => {
    const slot = categorySlotOf('role', 'stand_in');
    expect(slot).toBeGreaterThanOrEqual(1);
    expect(slot).toBeLessThanOrEqual(CATEGORY_SLOT_COUNT);
    expect(categorySlotOf('role', 'stand_in')).toBe(slot);
  });

  it('has exactly one literal class per ramp step the theme emits', () => {
    expect(CATEGORY_SLOT_COUNT).toBe(EV_CATEGORY_COUNT);
    for (const table of [CATEGORY_RING_CLASS, CATEGORY_SWATCH_CLASS, CATEGORY_BAR_CLASS]) {
      expect(Object.keys(table)).toHaveLength(EV_CATEGORY_COUNT);
    }
    expect(CATEGORY_RING_CLASS[1]).toBe('ring-ev-cat-1');
    expect(CATEGORY_BAR_CLASS[5]).toBe('border-ev-cat-5 bg-ev-cat-5/20');
  });
});

describe('categoryLegendOf', () => {
  it('lists distinct values, known vocabulary in declared order', () => {
    const legend = categoryLegendOf('depictionScope', [
      row('a', { depictionScope: 'full' }),
      row('b', { depictionScope: 'exterior' }),
      row('c', { depictionScope: 'full' }),
      row('d', {}),
    ]);
    expect(legend).toEqual({
      field: 'depictionScope',
      entries: [
        { value: 'exterior', slot: 1 },
        { value: 'full', slot: 5 },
      ],
      otherCount: 0,
    });
  });

  it('collapses more than five values into "other" in the LEGEND only', () => {
    const rows = ['a', 'b', 'c', 'd', 'e', 'f', 'g'].map((value) => row(value, { role: value }));
    const legend = categoryLegendOf('role', rows);
    expect(legend?.entries).toHaveLength(5);
    expect(legend?.otherCount).toBe(2);
  });

  it('is null with no field or no values', () => {
    expect(categoryLegendOf(null, [row('a', { depictionScope: 'full' })])).toBeNull();
    expect(categoryLegendOf('depictionScope', [row('a', {})])).toBeNull();
  });
});

describe('edgeValueLabel', () => {
  const t = (key: string) => `t(${key})`;

  it('localizes the five depictionScope values', () => {
    expect(edgeValueLabel(t, 'depictionScope', 'exterior')).toBe(
      't(VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_EXTERIOR)'
    );
    expect(edgeValueLabel(t, 'depictionScope', 'full')).toBe(
      't(VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_FULL)'
    );
  });

  it('humanizes an unknown value rather than printing a raw slug', () => {
    expect(edgeValueLabel(t, 'role', 'stand_in')).toBe('Stand in');
    expect(edgeValueLabel(t, 'depictionScope', 'underwater')).toBe('Underwater');
  });
});
