/**
 * The guest joins start (decision U7) on the linked range: `searchMatchSpan`'s range
 * start (`?ts=`) and guest (`?gj=`) options, the range drawn from the range start, the
 * `story` kind, and `guestJoinsMarker`.
 */
import { describe, expect, it } from 'vitest';

import { builtinMarkerPalette } from '@/config/marker-tokens';
import { resolveMarkerColor } from '@/config/marker-colors';
import {
  GUEST_JOINS_MARKER_KIND,
  LINKED_RANGE_BAR_ID,
  guestJoinsMarker,
  linkedRangeMarkers,
  searchMatchSpan,
} from '../searchMatchBar';

const palette = builtinMarkerPalette('dark');

describe('searchMatchSpan with a range start and a guest', () => {
  it('keeps the open point and records the range start before it', () => {
    expect(searchMatchSpan(200, 351, null, { rangeStartSeconds: 162 })).toEqual({
      startSeconds: 200,
      endSeconds: 351,
      rangeStartSeconds: 162,
    });
  });

  it('ignores a range start after the open point', () => {
    expect(searchMatchSpan(200, 351, null, { rangeStartSeconds: 250 })).toEqual({
      startSeconds: 200,
      endSeconds: 351,
    });
  });

  it('ignores a range start equal to the open point', () => {
    expect(searchMatchSpan(200, 351, null, { rangeStartSeconds: 200 })).toEqual({
      startSeconds: 200,
      endSeconds: 351,
    });
  });

  it('keeps a guest inside [range start, end)', () => {
    const span = searchMatchSpan(200, 351, null, {
      rangeStartSeconds: 162,
      guestJoinsSeconds: 200,
    });
    expect(span?.guestJoinsSeconds).toBe(200);
    expect(
      searchMatchSpan(200, 351, null, { rangeStartSeconds: 162, guestJoinsSeconds: 162 })
        ?.guestJoinsSeconds
    ).toBe(162);
  });

  it('drops a guest before the range start or at or after the end', () => {
    expect(
      searchMatchSpan(200, 351, null, { rangeStartSeconds: 162, guestJoinsSeconds: 100 })
        ?.guestJoinsSeconds
    ).toBeUndefined();
    expect(
      searchMatchSpan(200, 351, null, { guestJoinsSeconds: 351 })?.guestJoinsSeconds
    ).toBeUndefined();
    expect(
      searchMatchSpan(200, 351, null, { guestJoinsSeconds: Number.NaN })?.guestJoinsSeconds
    ).toBeUndefined();
  });

  it('accepts parts that begin at the range start, before the open point', () => {
    const span = searchMatchSpan(
      200,
      351,
      [
        { startSeconds: 162, endSeconds: 240 },
        { startSeconds: 300, endSeconds: 351 },
      ],
      { rangeStartSeconds: 162, guestJoinsSeconds: 200 }
    );
    expect(span?.parts).toEqual([
      { startSeconds: 162, endSeconds: 240 },
      { startSeconds: 300, endSeconds: 351 },
    ]);
    expect(span?.kind).toBe('interview');
  });

  it('falls back to one part from the range start when no part is usable', () => {
    const span = searchMatchSpan(200, 351, [{ startSeconds: 10, endSeconds: 20 }], {
      rangeStartSeconds: 162,
    });
    expect(span?.parts).toEqual([{ startSeconds: 162, endSeconds: 351 }]);
  });

  it('carries the story kind, with or without parts', () => {
    expect(searchMatchSpan(100, 900, null, { kind: 'story' })?.kind).toBe('story');
    expect(
      searchMatchSpan(100, 900, [{ startSeconds: 100, endSeconds: 400 }], { kind: 'story' })?.kind
    ).toBe('story');
  });
});

describe('linkedRangeMarkers from the range start', () => {
  it('draws the whole range from the range start when there are no parts', () => {
    const span = searchMatchSpan(200, 351, null, { rangeStartSeconds: 162 });
    const markers = linkedRangeMarkers(span!, 'Interview', 6);
    expect(markers).toHaveLength(1);
    expect(markers[0].temporal).toEqual({ type: 'SPAN', start: '168.000', end: '357.000' });
    expect((markers[0].data as { startMs: number }).startMs).toBe(162_000);
  });
});

describe('guestJoinsMarker', () => {
  it('is null without a guest', () => {
    expect(guestJoinsMarker({ startSeconds: 1, endSeconds: 2 }, 'Guest joins', palette)).toBeNull();
  });

  it('is a moment in player time with the unshifted click time and the people colour', () => {
    const marker = guestJoinsMarker(
      { startSeconds: 200, endSeconds: 351, rangeStartSeconds: 162, guestJoinsSeconds: 200 },
      'Guest joins',
      palette,
      6
    );
    expect(marker?.temporal).toEqual({ type: 'MOMENT', time: '206.000' });
    expect(marker?.label).toBe('Guest joins');
    expect(marker?.data).toEqual({
      segmentId: `${LINKED_RANGE_BAR_ID}:${GUEST_JOINS_MARKER_KIND}`,
      barId: LINKED_RANGE_BAR_ID,
      startMs: 200_000,
      kind: GUEST_JOINS_MARKER_KIND,
      entityColor: resolveMarkerColor({ colorToken: 'people' }, palette),
    });
  });

  it('has its own segment id, so its colour does not paint the range markers', () => {
    const marker = guestJoinsMarker(
      { startSeconds: 200, endSeconds: 351, guestJoinsSeconds: 250 },
      'Guest joins',
      palette
    );
    expect((marker?.data as { segmentId: string }).segmentId).not.toBe(LINKED_RANGE_BAR_ID);
  });
});
