/**
 * The relationship timeline's lane model: one lane
 * per counterpart, a bar per two-date edge, a marker per one-date edge, a hollow marker per
 * undated edge, a scale over the edge dates, and the no-dates fallback.
 */

import { describe, expect, it } from 'vitest';
import type { RelationshipSectionRow } from '../../api';
import {
  LANE_INSET_PCT,
  MIN_BAR_PCT,
  createdAtMarkersOf,
  relationshipTimelineOf,
} from '../support/relationshipTimelineModel';

function row(
  relationshipId: string,
  counterpartId: string,
  metadata: Record<string, unknown>,
  createdAt: string | null = '2026-09-12T10:00:00Z'
): RelationshipSectionRow {
  return {
    relationshipId,
    relationshipType: 'depicts',
    direction: 'incoming',
    counterpart: {
      entityId: counterpartId,
      title: `Place ${counterpartId}`,
      entityTypeId: 'location',
      tombstone: false,
    },
    metadata,
    createdAt,
  };
}

// Mockup C: Maple Street (exterior, twice), Stage 12 (interior), the backlot (full).
const ROWS = [
  row('k1', 'maple-street', {
    depictionScope: 'exterior',
    startDate: '2001-01-01',
    endDate: '2002-12-31',
  }),
  row('s1', 'stage-12', {
    depictionScope: 'interior',
    startDate: '2009-01-01',
    endDate: '2017-06-30',
  }),
  row('a1', 'backlot', { depictionScope: 'full', startDate: '2014-01-01', endDate: '2016-01-01' }),
  row('k2', 'maple-street', {
    depictionScope: 'exterior',
    startDate: '2019-01-01',
    endDate: '2021-12-31',
  }),
];

describe('relationshipTimelineOf', () => {
  it('draws one lane per counterpart and one bar per two-date edge', () => {
    const model = relationshipTimelineOf(
      ROWS,
      { relationshipType: 'depicts' },
      'depictionScope',
      'Untitled'
    );
    expect(model.dated).toBe(true);
    expect(model.lanes.map((lane) => [lane.counterpartId, lane.items.length])).toEqual([
      ['maple-street', 2],
      ['stage-12', 1],
      ['backlot', 1],
    ]);
    const [first, second] = model.lanes[0].items;
    expect(first.kind).toBe('bar');
    expect(second.kind).toBe('bar');
    // The scale spans min → max of every edge date: the first bar starts at the inset and
    // the last one ends at the far inset.
    expect(first.left).toBeCloseTo(LANE_INSET_PCT, 6);
    expect(second.left + second.width).toBeCloseTo(100 - LANE_INSET_PCT, 6);
    // Bars carry the SAME category slot the map's pins do.
    expect(first).toMatchObject({ category: 'exterior', slot: 1 });
    expect(model.lanes[2].items[0]).toMatchObject({ category: 'full', slot: 5 });
  });

  it('orders lanes by their earliest date when the profile names no sort', () => {
    const model = relationshipTimelineOf(
      [ROWS[2], ROWS[1], ROWS[0]],
      { relationshipType: 'depicts' },
      null,
      'Untitled'
    );
    expect(model.lanes.map((lane) => lane.counterpartId)).toEqual([
      'maple-street',
      'stage-12',
      'backlot',
    ]);
  });

  it('keeps the SERVER order when the profile sorts', () => {
    const model = relationshipTimelineOf(
      [ROWS[2], ROWS[1], ROWS[0]],
      { relationshipType: 'depicts', sort: { field: 'title', direction: 'asc' } },
      null,
      'Untitled'
    );
    expect(model.lanes.map((lane) => lane.counterpartId)).toEqual([
      'backlot',
      'stage-12',
      'maple-street',
    ]);
  });

  it('draws a one-date edge as a MARKER and an undated edge as a hollow, clamped marker', () => {
    const model = relationshipTimelineOf(
      [
        ROWS[0],
        row('m1', 'backlot', { startDate: '2015-06-01' }),
        // createdAt (2026) lies past every edge date: clamped to the scale's end.
        row('u1', 'stage-12', { note: 'no dates yet' }),
      ],
      null,
      null,
      'Untitled'
    );
    const marker = model.lanes.find((lane) => lane.counterpartId === 'backlot')!.items[0];
    const undated = model.lanes.find((lane) => lane.counterpartId === 'stage-12')!.items[0];
    expect(marker.kind).toBe('marker');
    expect(marker.width).toBe(0);
    expect(undated.kind).toBe('undated');
    expect(undated.left).toBeCloseTo(100 - LANE_INSET_PCT, 6);
    // The undated lane sorts last — it has no earliest date.
    expect(model.lanes[model.lanes.length - 1].counterpartId).toBe('stage-12');
  });

  it('never draws a bar narrower than the minimum, nor past the lane', () => {
    const model = relationshipTimelineOf(
      [
        row('a', 'x', { startDate: '2000-01-01', endDate: '2000-01-02' }),
        row('b', 'y', { startDate: '2020-01-01', endDate: '2020-01-02' }),
      ],
      null,
      null,
      'Untitled'
    );
    const last = model.lanes[1].items[0];
    expect(last.width).toBeGreaterThanOrEqual(MIN_BAR_PCT);
    expect(last.left + last.width).toBeLessThanOrEqual(100 - LANE_INSET_PCT + 1e-9);
  });

  it('labels the axis with year ticks inside the scale', () => {
    const model = relationshipTimelineOf(ROWS, null, null, 'Untitled');
    expect(model.ticks.length).toBeGreaterThan(1);
    expect(model.ticks.length).toBeLessThanOrEqual(8);
    for (const tick of model.ticks) {
      expect(tick.year).toBeGreaterThanOrEqual(2001);
      expect(tick.year).toBeLessThanOrEqual(2021);
      expect(tick.position).toBeGreaterThanOrEqual(LANE_INSET_PCT);
      expect(tick.position).toBeLessThanOrEqual(100 - LANE_INSET_PCT);
    }
  });

  it('reports NOT dated when no edge carries any date — the fallback signal', () => {
    const model = relationshipTimelineOf(
      [row('a', 'x', { note: 'n' }), row('b', 'y', {})],
      null,
      null,
      'Untitled'
    );
    expect(model.dated).toBe(false);
    expect(model.ticks).toEqual([]);
  });
});

describe('createdAtMarkersOf — the fallback strip', () => {
  it('places each link at the moment it was made, labelled by its counterpart', () => {
    const markers = createdAtMarkersOf(
      [
        row('b', 'second', {}, '2026-09-12T10:00:00Z'),
        row('a', 'first', {}, '2026-01-01T10:00:00Z'),
        row('c', 'never', {}, null),
      ],
      'Untitled'
    );
    expect(markers.map((marker) => [marker.field, marker.label])).toEqual([
      ['a', 'Place first'],
      ['b', 'Place second'],
    ]);
    expect(markers[0].kind).toBe('datetime');
    expect(markers[0].position).toBeLessThan(markers[1].position);
  });
});
