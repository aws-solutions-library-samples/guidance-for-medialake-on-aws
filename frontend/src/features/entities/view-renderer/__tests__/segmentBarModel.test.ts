/**
 * The segment bar's pure model: which links are placed, where, and which are listed under
 * the bar. Rows are built minimally; only the fields the model reads are present.
 */

import { describe, expect, it } from 'vitest';
import type { RelationshipSectionRow } from '../../api';
import {
  MIN_SEGMENT_PCT,
  segmentBarOf,
  segmentFieldsOf,
  segmentRangeOf,
} from '../relationships/segmentBarModel';
import type { ViewSectionDefinition } from '../types';

const section = (bindings?: Record<string, unknown>): ViewSectionDefinition => ({
  id: 's',
  component: 'segment-bar',
  ...(bindings ? { bindings } : {}),
});

function row(id: string, counterpart: string, metadata: Record<string, unknown>) {
  return {
    relationshipId: id,
    relationshipType: 'has-participant',
    direction: 'outgoing',
    counterpart: {
      entityId: counterpart,
      title: counterpart,
      entityTypeId: 'person',
      tombstone: false,
    },
    metadata,
  } as RelationshipSectionRow;
}

describe('segmentFieldsOf', () => {
  it('defaults to startTime / endTime and trims an authored name', () => {
    expect(segmentFieldsOf(section())).toEqual({ start: 'startTime', end: 'endTime' });
    expect(segmentFieldsOf(section({ startField: ' from ', endField: 'to' }))).toEqual({
      start: 'from',
      end: 'to',
    });
    expect(segmentFieldsOf(section({ startField: '', endField: 3 }))).toEqual({
      start: 'startTime',
      end: 'endTime',
    });
  });
});

describe('segmentRangeOf', () => {
  const fields = { start: 'startTime', end: 'endTime' };
  it('reads timecode strings and plain seconds, and refuses everything else', () => {
    expect(
      segmentRangeOf(row('r', 'a', { startTime: '00:01:30.5', endTime: 120 }), fields)
    ).toEqual({
      startSeconds: 90.5,
      endSeconds: 120,
    });
    expect(segmentRangeOf(row('r', 'a', { startTime: 10, endTime: 10 }), fields)).toBeNull();
    expect(segmentRangeOf(row('r', 'a', { startTime: 20, endTime: 10 }), fields)).toBeNull();
    expect(segmentRangeOf(row('r', 'a', { startTime: 10 }), fields)).toBeNull();
    expect(
      segmentRangeOf(row('r', 'a', { startTime: '2024-05-01', endTime: '2024-06-01' }), fields)
    ).toBeNull();
  });
});

describe('segmentBarOf', () => {
  it('scales from the earliest start to the latest end and groups by counterpart', () => {
    const model = segmentBarOf(
      [
        row('r1', 'a', { startTime: 100, endTime: 200 }),
        row('r2', 'b', { startTime: 300, endTime: 500 }),
        row('r3', 'a', { startTime: 400, endTime: 500 }),
      ],
      section()
    );
    expect([model.min, model.max]).toEqual([100, 500]);
    expect(model.tracks.map((track) => track.counterpartId)).toEqual(['a', 'b']);
    expect(model.tracks[0].segments.map((segment) => [segment.left, segment.width])).toEqual([
      [0, 25],
      [75, 25],
    ]);
    expect(model.unplaced).toEqual([]);
  });

  it('never draws a segment narrower than the minimum, nor past the right edge', () => {
    const model = segmentBarOf(
      [
        row('r1', 'a', { startTime: 0, endTime: 1000 }),
        row('r2', 'b', { startTime: 999.9, endTime: 1000 }),
      ],
      section()
    );
    const tiny = model.tracks[1].segments[0];
    expect(tiny.width).toBe(MIN_SEGMENT_PCT);
    expect(tiny.left + tiny.width).toBeLessThanOrEqual(100);
  });

  it('lists rows without a usable range, in row order, and has no scale when none is placed', () => {
    const only = segmentBarOf([row('r1', 'a', {}), row('r2', 'b', { startTime: 5 })], section());
    expect(only.tracks).toEqual([]);
    expect([only.min, only.max]).toEqual([null, null]);
    expect(only.unplaced.map((entry) => entry.relationshipId)).toEqual(['r1', 'r2']);
  });
});
