/**
 * The search-match marker bar.
 *
 * The one bar on the player that is not a server lane. What is worth pinning is not that
 * it produces a marker — it is the three properties that keep it from behaving like a lane
 * and quietly disappearing:
 *
 * 1. the span is validated ONCE, so the spec and the marker cannot disagree and leave a
 *    bar mounted with nothing in it (a visibly empty lane reads as a loading bug);
 * 2. it is always visible, because it is the reason the page was opened;
 * 3. the marker is a SPAN, not a moment, because the point is how far the match extends.
 */

import { describe, expect, it } from 'vitest';
import { TimedItemTemporalType } from '@byomakase/omakase-player';

import { builtinMarkerPalette } from '@/config/marker-tokens';
import {
  LINKED_RANGE_BAR_ID,
  MAX_RANGE_PARTS,
  SEARCH_MATCH_BAR_ID,
  linkedRangeMarkers,
  parseRangeParts,
  searchMatchBarSpec,
  searchMatchMarker,
  searchMatchSpan,
  serializeRangeParts,
} from '../searchMatchBar';

const palette = builtinMarkerPalette('dark');

describe('searchMatchSpan', () => {
  it('accepts a real span', () => {
    expect(searchMatchSpan(12.5, 18.25)).toEqual({ startSeconds: 12.5, endSeconds: 18.25 });
  });

  it('accepts a span starting at zero', () => {
    // 0 is a legitimate in point — a match at the head of the media — so a truthiness
    // check here would silently drop the highlight for exactly those results.
    expect(searchMatchSpan(0, 5)).toEqual({ startSeconds: 0, endSeconds: 5 });
  });

  it('rejects a missing end, which is the common case', () => {
    // Every route into an asset other than a semantic search result has `t` without `te`,
    // or neither. Those must not build a bar.
    expect(searchMatchSpan(12.5, undefined)).toBeNull();
    expect(searchMatchSpan(undefined, undefined)).toBeNull();
  });

  it('rejects a zero-length or reversed span', () => {
    // Neither can be drawn, and a reversed one would mark a region the playhead has
    // already passed.
    expect(searchMatchSpan(10, 10)).toBeNull();
    expect(searchMatchSpan(10, 4)).toBeNull();
  });

  it('rejects non-finite and negative values', () => {
    expect(searchMatchSpan(Number.NaN, 5)).toBeNull();
    expect(searchMatchSpan(0, Number.POSITIVE_INFINITY)).toBeNull();
    expect(searchMatchSpan(-1, 5)).toBeNull();
  });
});

describe('searchMatchBarSpec', () => {
  it('is always visible', () => {
    // A candidate lane arrives hidden because a reader opts into unapproved content. This
    // bar is the reason the page was opened, so mounting it hidden would be
    // indistinguishable from not building it.
    expect(searchMatchBarSpec('Search match', palette).visible).toBe(true);
  });

  it('uses a fixed id so a second navigation replaces the bar', () => {
    // Not a server-shaped id, so it cannot collide with a lane's; and fixed, so navigating
    // to a second moment swaps this bar rather than stacking another beside it.
    expect(searchMatchBarSpec('a', palette).id).toBe(SEARCH_MATCH_BAR_ID);
    expect(searchMatchBarSpec('b', palette).id).toBe(searchMatchBarSpec('a', palette).id);
  });

  it('resolves to a concrete paintable colour', () => {
    // Konva cannot read a CSS variable, so an unresolved token would render invisible.
    expect(searchMatchBarSpec('Search match', palette).color).toMatch(/^#|^rgb/);
  });

  it('carries the label through for the track name', () => {
    expect(searchMatchBarSpec('Correspondance', palette).label).toBe('Correspondance');
  });
});

describe('searchMatchMarker', () => {
  const span = { startSeconds: 12.5, endSeconds: 18.25 };

  it('is a SPAN, not a moment', () => {
    // A moment marker would draw a tick at the seek point and leave the user unable to
    // tell whether the match lasts two seconds or two minutes.
    expect(searchMatchMarker(span, 'Search match').temporal.type).toBe(TimedItemTemporalType.SPAN);
  });

  it('formats its bounds as second strings, matching the lane projection', () => {
    // The library's timebase takes formatted values; numbers place the marker at 0.
    const temporal = searchMatchMarker(span, 'Search match').temporal as {
      start: string;
      end: string;
    };
    expect(temporal.start).toBe('12.500');
    expect(temporal.end).toBe('18.250');
  });

  it('does not claim a segment id that an editor could try to open', () => {
    // The payload shape is shared with lane markers, whose click handler resolves a
    // segment to edit. There is no such row here, so a fabricated id would open an editor
    // on nothing.
    const data = searchMatchMarker(span, 'Search match').data as { segmentId: string };
    expect(data.segmentId).toBe(SEARCH_MATCH_BAR_ID);
  });
});

describe('searchMatchSpan with parts (an interview)', () => {
  it('marks the span as an interview and keeps its parts', () => {
    expect(
      searchMatchSpan(100, 400, [
        { startSeconds: 100, endSeconds: 200 },
        { startSeconds: 250, endSeconds: 400 },
      ])
    ).toEqual({
      startSeconds: 100,
      endSeconds: 400,
      parts: [
        { startSeconds: 100, endSeconds: 200 },
        { startSeconds: 250, endSeconds: 400 },
      ],
      kind: 'interview',
    });
  });

  it('drops parts outside the span, overlapping, reversed or non-finite', () => {
    const span = searchMatchSpan(100, 400, [
      { startSeconds: 50, endSeconds: 150 }, // starts before the span
      { startSeconds: 100, endSeconds: 200 },
      { startSeconds: 180, endSeconds: 220 }, // overlaps the previous part
      { startSeconds: 260, endSeconds: 240 }, // reversed
      { startSeconds: Number.NaN, endSeconds: 300 },
      { startSeconds: 300, endSeconds: 450 }, // ends after the span
      { startSeconds: 300, endSeconds: 400 },
    ]);
    expect(span?.parts).toEqual([
      { startSeconds: 100, endSeconds: 200 },
      { startSeconds: 300, endSeconds: 400 },
    ]);
  });

  it('uses the whole span when no part survives', () => {
    const span = searchMatchSpan(100, 400, [{ startSeconds: 500, endSeconds: 600 }]);
    expect(span).toEqual({
      startSeconds: 100,
      endSeconds: 400,
      parts: [{ startSeconds: 100, endSeconds: 400 }],
      kind: 'interview',
    });
  });

  it('treats an empty parts list as an interview with one part', () => {
    expect(searchMatchSpan(100, 400, [])?.parts).toEqual([{ startSeconds: 100, endSeconds: 400 }]);
  });

  it(`reads at most ${MAX_RANGE_PARTS} parts`, () => {
    const parts = Array.from({ length: MAX_RANGE_PARTS + 4 }, (_, i) => ({
      startSeconds: i * 10,
      endSeconds: i * 10 + 5,
    }));
    expect(searchMatchSpan(0, 1000, parts)?.parts).toHaveLength(MAX_RANGE_PARTS);
  });

  it('is still null for an unusable span, parts or not', () => {
    expect(searchMatchSpan(100, undefined, [{ startSeconds: 100, endSeconds: 200 }])).toBeNull();
  });
});

describe('parseRangeParts', () => {
  it('reads start-end pairs, tolerating whitespace', () => {
    expect(parseRangeParts('162.58-240, 300-351.585')).toEqual([
      { startSeconds: 162.58, endSeconds: 240 },
      { startSeconds: 300, endSeconds: 351.585 },
    ]);
  });

  it('sorts the parts by start', () => {
    expect(parseRangeParts('300-351,100-200')).toEqual([
      { startSeconds: 100, endSeconds: 200 },
      { startSeconds: 300, endSeconds: 351 },
    ]);
  });

  it('skips malformed pairs and pairs that do not move forward', () => {
    expect(parseRangeParts('abc,1-2-3,-5-10,10-10,20-15,30-40')).toEqual([
      { startSeconds: 30, endSeconds: 40 },
    ]);
  });

  it('is null for empty, missing or wholly invalid text', () => {
    expect(parseRangeParts('')).toBeNull();
    expect(parseRangeParts(null)).toBeNull();
    expect(parseRangeParts(undefined)).toBeNull();
    expect(parseRangeParts('nope')).toBeNull();
  });

  it(`reads at most ${MAX_RANGE_PARTS} pairs`, () => {
    const text = Array.from({ length: 20 }, (_, i) => `${i * 10}-${i * 10 + 5}`).join(',');
    expect(parseRangeParts(text)).toHaveLength(MAX_RANGE_PARTS);
  });
});

describe('serializeRangeParts', () => {
  it('writes three-decimal pairs with trailing zeros trimmed', () => {
    expect(
      serializeRangeParts([
        { startSeconds: 162.58, endSeconds: 240 },
        { startSeconds: 300.12345, endSeconds: 351.5 },
      ])
    ).toBe('162.58-240,300.123-351.5');
  });

  it('drops invalid parts, and is undefined when nothing is left', () => {
    expect(
      serializeRangeParts([
        { startSeconds: Number.NaN, endSeconds: 10 },
        { startSeconds: 20, endSeconds: 10 },
        { startSeconds: -1, endSeconds: 10 },
        { startSeconds: 30, endSeconds: 40 },
      ])
    ).toBe('30-40');
    expect(serializeRangeParts([{ startSeconds: 20, endSeconds: 10 }])).toBeUndefined();
    expect(serializeRangeParts([])).toBeUndefined();
    expect(serializeRangeParts(null)).toBeUndefined();
  });

  it('round-trips through parseRangeParts', () => {
    const parts = [
      { startSeconds: 162.58, endSeconds: 240 },
      { startSeconds: 300, endSeconds: 351.585 },
    ];
    expect(parseRangeParts(serializeRangeParts(parts))).toEqual(parts);
  });
});

describe('linkedRangeMarkers', () => {
  type Temporal = { type: string; start: string; end: string };
  type Data = { segmentId: string; barId: string; startMs: number };

  it('draws one span per part', () => {
    const markers = linkedRangeMarkers(
      {
        startSeconds: 100,
        endSeconds: 400,
        parts: [
          { startSeconds: 100, endSeconds: 200 },
          { startSeconds: 300, endSeconds: 400 },
        ],
        kind: 'interview',
      },
      'Interview'
    );
    expect(markers).toHaveLength(2);
    expect(markers.map((m) => (m.temporal as Temporal).start)).toEqual(['100.000', '300.000']);
    expect(markers.map((m) => (m.temporal as Temporal).end)).toEqual(['200.000', '400.000']);
    expect(markers.every((m) => m.temporal.type === TimedItemTemporalType.SPAN)).toBe(true);
    expect(markers.every((m) => m.label === 'Interview')).toBe(true);
  });

  it('draws the whole span when there are no parts', () => {
    const markers = linkedRangeMarkers({ startSeconds: 12.5, endSeconds: 18.25 }, 'Segment');
    expect(markers).toHaveLength(1);
    expect(markers[0].temporal).toMatchObject({ start: '12.500', end: '18.250' });
  });

  it('adds the offset to place the span in player time, clamped at 0', () => {
    const shifted = linkedRangeMarkers({ startSeconds: 100, endSeconds: 200 }, 'Segment', 6);
    expect(shifted[0].temporal).toMatchObject({ start: '106.000', end: '206.000' });

    const clamped = linkedRangeMarkers({ startSeconds: 10, endSeconds: 200 }, 'Segment', -50);
    expect(clamped[0].temporal).toMatchObject({ start: '0.000', end: '150.000' });
  });

  it('keeps the unshifted start in the click payload, on the linked-range bar', () => {
    const [marker] = linkedRangeMarkers({ startSeconds: 162.58, endSeconds: 351 }, 'Segment', 6);
    expect(marker.data as Data).toEqual({
      segmentId: LINKED_RANGE_BAR_ID,
      barId: LINKED_RANGE_BAR_ID,
      startMs: 162580,
    });
  });
});
