/**
 * Segment rows → marker args.
 *
 * The assertions that matter are the ones tied to real library behaviour rather
 * than to our own shapes:
 *
 * - temporal times are numeric STRINGS in seconds, because the library parses
 *   them with `Number()`;
 * - `start <= end` always holds, because `TimedItemTemporalUtil.validate` THROWS
 *   on a reversed span and would take out the whole batch, not just the bad row;
 * - the segment id travels in `data`, because `MarkerArgs` has no id field at all
 *   (`TimedItem` assigns its own uuid).
 */
import { describe, it, expect, vi } from 'vitest';
import { TimedItemTemporalType } from '@byomakase/omakase-player';
import {
  projectSegmentsToMarkers,
  readMarkerPayload,
  type MarkerPayloadData,
} from '../markerBarProjection';
import type { SegmentItem } from '@/features/asset-detail/api/segments';

const BAR = 'audio.transcript:production';

/**
 * The invariant `TimedItemTemporalUtil.validate` enforces at runtime, restated
 * here because the library is aliased to a stub under jsdom and cannot be
 * called. `pnpm typecheck` covers the SHAPE against the real definitions (the
 * projection uses the enum, not a cast); this covers the ORDERING rule, which is
 * the one that throws and takes a whole batch down with it.
 */
function expectValidTemporal(temporal: MarkerArgsTemporal) {
  if (temporal.type === TimedItemTemporalType.SPAN) {
    expect(Number.isFinite(Number(temporal.start))).toBe(true);
    expect(Number.isFinite(Number(temporal.end))).toBe(true);
    expect(Number(temporal.start)).toBeLessThanOrEqual(Number(temporal.end));
  } else {
    expect(Number.isFinite(Number(temporal.time))).toBe(true);
  }
}

type MarkerArgsTemporal =
  | { type: typeof TimedItemTemporalType.MOMENT; time: string }
  | { type: typeof TimedItemTemporalType.SPAN; start: string; end: string };

function item(over: Partial<SegmentItem> = {}): SegmentItem {
  return {
    id: 'seg-1',
    timeRange: null,
    startMs: 1000,
    endMs: 3000,
    payload: {},
    createdBy: null,
    createdByType: null,
    ...over,
  };
}

describe('projectSegmentsToMarkers — temporal shape', () => {
  it('emits a SPAN in numeric seconds for a real range', () => {
    const [marker] = projectSegmentsToMarkers([item({ startMs: 1500, endMs: 4250 })], {
      barId: BAR,
    });
    expect(marker.temporal).toEqual({
      type: 'SPAN',
      start: '1.500',
      end: '4.250',
    });
  });

  it('emits a MOMENT for a zero-length row', () => {
    const [marker] = projectSegmentsToMarkers([item({ startMs: 2000, endMs: 2000 })], {
      barId: BAR,
    });
    expect(marker.temporal).toEqual({ type: 'MOMENT', time: '2.000' });
  });

  it('keeps sub-second precision', () => {
    // Truncating to whole seconds would stack every cue of a transcript onto
    // second boundaries.
    const [marker] = projectSegmentsToMarkers([item({ startMs: 1234, endMs: 1567 })], {
      barId: BAR,
    });
    expect(marker.temporal).toMatchObject({ start: '1.234', end: '1.567' });
  });

  it('emits times the library parser reads back as the original seconds', () => {
    // The library parses with `Number()`, so this is the actual round trip.
    const [marker] = projectSegmentsToMarkers([item({ startMs: 4250, endMs: 9750 })], {
      barId: BAR,
    });
    const temporal = marker.temporal as MarkerArgsTemporal;
    expect(temporal.type).toBe('SPAN');
    if (temporal.type === TimedItemTemporalType.SPAN) {
      expect(Number(temporal.start)).toBe(4.25);
      expect(Number(temporal.end)).toBe(9.75);
    }
  });

  it('never emits a temporal the validator would reject', () => {
    const markers = projectSegmentsToMarkers(
      [
        item({ id: 'a', startMs: 0, endMs: 0 }),
        item({ id: 'b', startMs: 1000, endMs: 2000 }),
        item({ id: 'c', startMs: 500, endMs: 400 }),
        item({ id: 'd', startMs: 90 * 60 * 1000, endMs: 91 * 60 * 1000 }),
      ],
      { barId: BAR }
    );
    expect(markers).toHaveLength(4);
    for (const marker of markers) {
      expectValidTemporal(marker.temporal as MarkerArgsTemporal);
    }
  });
});

describe('projectSegmentsToMarkers — malformed rows', () => {
  it('collapses a REVERSED range to a moment instead of throwing', () => {
    // `validateSpan` throws on start > end, and a throw inside `addTimedItems`
    // would lose the whole batch — every other marker in the lane with it. The
    // end is what is untrustworthy, so the row survives at the time we do know.
    const [marker] = projectSegmentsToMarkers([item({ startMs: 5000, endMs: 2000 })], {
      barId: BAR,
    });
    expect(marker.temporal).toEqual({ type: 'MOMENT', time: '5.000' });
    expectValidTemporal(marker.temporal as MarkerArgsTemporal);
  });

  it('collapses a non-finite end to a moment', () => {
    for (const endMs of [NaN, Infinity, undefined as unknown as number]) {
      const [marker] = projectSegmentsToMarkers([item({ startMs: 1000, endMs })], { barId: BAR });
      expect(marker.temporal).toEqual({ type: 'MOMENT', time: '1.000' });
    }
  });

  it('drops a row that cannot be placed at all', () => {
    // Rendering an unplaceable row at 0 would assert something false about the
    // media, which is worse than omitting it.
    const markers = projectSegmentsToMarkers(
      [
        item({ id: 'nan', startMs: NaN }),
        item({ id: 'neg', startMs: -1 }),
        item({ id: 'inf', startMs: Infinity }),
        item({ id: 'ok', startMs: 10, endMs: 20 }),
      ],
      { barId: BAR }
    );
    expect(markers).toHaveLength(1);
    expect((markers[0].data as MarkerPayloadData).segmentId).toBe('ok');
  });

  it('keeps a row that starts exactly at zero', () => {
    // 0 is a legitimate start; only NEGATIVE is unplaceable.
    const markers = projectSegmentsToMarkers([item({ startMs: 0, endMs: 500 })], { barId: BAR });
    expect(markers).toHaveLength(1);
    expect(markers[0].temporal).toMatchObject({ start: '0.000' });
  });

  it('returns an empty array for no input', () => {
    expect(projectSegmentsToMarkers([], { barId: BAR })).toEqual([]);
  });
});

describe('projectSegmentsToMarkers — identity and labels', () => {
  it('carries the segment id in data, since a marker has no settable id', () => {
    const [marker] = projectSegmentsToMarkers([item({ id: 'seg-42' })], { barId: BAR });
    expect(marker.data).toEqual({ segmentId: 'seg-42', barId: BAR, startMs: 1000 });
    // Explicitly: we do NOT try to set an id the library would ignore.
    expect(marker).not.toHaveProperty('id');
  });

  it('stamps the bar id so one handler can serve every bar', () => {
    const [marker] = projectSegmentsToMarkers([item()], { barId: 'people.appearances:candidate' });
    expect((marker.data as MarkerPayloadData).barId).toBe('people.appearances:candidate');
  });

  it('prefers the server-resolved label', () => {
    const resolveLabel = vi.fn(() => 'Speaker 1: hello');
    const [marker] = projectSegmentsToMarkers([item({ payload: { label: 'ignored' } })], {
      barId: BAR,
      resolveLabel,
    });
    expect(marker.label).toBe('Speaker 1: hello');
    expect(resolveLabel).toHaveBeenCalledTimes(1);
  });

  it('falls back to the payload label when no resolver is given', () => {
    const [marker] = projectSegmentsToMarkers([item({ payload: { label: 'Wide shot' } })], {
      barId: BAR,
    });
    expect(marker.label).toBe('Wide shot');
  });

  it('falls back to the payload label when the resolver returns nothing', () => {
    const [marker] = projectSegmentsToMarkers([item({ payload: { label: 'Wide shot' } })], {
      barId: BAR,
      resolveLabel: () => undefined,
    });
    expect(marker.label).toBe('Wide shot');
  });

  it('does NOT guess a label from an arbitrary payload field', () => {
    // The old `itemPrimaryText` fell back to "first string in the payload",
    // which could surface an internal id or a language code as a marker name.
    const [marker] = projectSegmentsToMarkers(
      [item({ payload: { speaker: 'speaker_0', language: 'en' } })],
      { barId: BAR }
    );
    expect(marker.label).toBeUndefined();
  });

  it('ignores a blank payload label', () => {
    const [marker] = projectSegmentsToMarkers([item({ payload: { label: '   ' } })], {
      barId: BAR,
    });
    expect(marker.label).toBeUndefined();
  });

  it('survives a missing payload', () => {
    const [marker] = projectSegmentsToMarkers(
      [item({ payload: undefined as unknown as Record<string, unknown> })],
      { barId: BAR }
    );
    expect(marker.label).toBeUndefined();
  });

  it('preserves input order', () => {
    // The track sorts by start time itself; the projection must not reorder, so a
    // caller comparing projections across versions sees a stable sequence.
    const markers = projectSegmentsToMarkers(
      [
        item({ id: 'c', startMs: 3000 }),
        item({ id: 'a', startMs: 1000 }),
        item({ id: 'b', startMs: 2000 }),
      ],
      { barId: BAR }
    );
    expect(markers.map((m) => (m.data as MarkerPayloadData).segmentId)).toEqual(['c', 'a', 'b']);
  });
});

describe('readMarkerPayload', () => {
  it('round-trips what the projection wrote', () => {
    const [marker] = projectSegmentsToMarkers([item({ id: 'seg-9', startMs: 7000 })], {
      barId: BAR,
    });
    expect(readMarkerPayload(marker.data)).toEqual({
      segmentId: 'seg-9',
      barId: BAR,
      startMs: 7000,
    });
  });

  it('rejects anything that is not a marker payload', () => {
    // The event payload is `Record<string, any>` on the library side, so this is
    // a real boundary rather than a formality.
    for (const value of [null, undefined, 'x', 7, {}, { segmentId: 'a' }, { barId: 'b' }]) {
      expect(readMarkerPayload(value)).toBeNull();
    }
  });

  it('defaults a missing startMs rather than returning null', () => {
    // A marker written by an older build still resolves to its segment; losing
    // the seek offset is recoverable, losing the identity is not.
    expect(readMarkerPayload({ segmentId: 'a', barId: 'b' })).toEqual({
      segmentId: 'a',
      barId: 'b',
      startMs: 0,
    });
  });
});

describe('projectSegmentsToMarkers — every stored row is a marker', () => {
  /**
   * There is no longer a derived-row kind to exclude. Coalescing into search units
   * happens in the indexer, in memory, from the whole lane — nothing derived is
   * ever stored — so the projection's only job is to drop rows that cannot be
   * PLACED (see the non-finite/negative start cases above), never rows by kind.
   *
   * The filter that used to live here read a `documentKind` discriminator that now
   * has one possible value. A predicate that always passes is worse than none: it
   * reads like a live guarantee while asserting nothing.
   */
  it('never filters on payload contents — the payload is producer-controlled', () => {
    // A namespace whose own bound schema carries a `chunk` field must not have its
    // real cues dropped. This was the reason the old filter keyed on a server
    // column rather than sniffing the payload, and it outlives that filter.
    const markers = projectSegmentsToMarkers(
      [
        item({
          id: 'obs-with-chunk-field',
          payload: { chunk: 'the drummer plays a chunk here', label: 'a real cue' },
        }),
      ],
      { barId: 'bar' }
    );

    expect(markers).toHaveLength(1);
    expect(markers[0].label).toBe('a real cue');
  });

  it('places every placeable row, so the count matches the lane', () => {
    // The rendered marker count agreeing with the bars endpoint's `markerCount` was
    // the original bug; with no derived rows the two are the same set by
    // construction.
    const markers = projectSegmentsToMarkers(
      [
        item({ id: 's-1', startMs: 0, endMs: 3500 }),
        item({ id: 's-2', startMs: 3500, endMs: 7500 }),
        item({ id: 's-3', startMs: 7500, endMs: 20000 }),
      ],
      { barId: 'audio.transcript:production' }
    );

    expect(markers.map((m) => (m.data as { segmentId: string }).segmentId)).toEqual([
      's-1',
      's-2',
      's-3',
    ]);
  });
});

describe('projectSegmentsToMarkers — link entity (a story band click-through)', () => {
  it('stamps the resolved entity on the marker data', () => {
    const [marker] = projectSegmentsToMarkers(
      [item({ payload: { kind: 'story', storyEntityId: 'e-1' } })],
      {
        barId: BAR,
        resolveLink: (row) =>
          row.payload.kind === 'story' ? String(row.payload.storyEntityId) : undefined,
      }
    );
    expect((marker.data as MarkerPayloadData).linkEntityId).toBe('e-1');
  });

  it('leaves the data without a link when none resolves', () => {
    const [marker] = projectSegmentsToMarkers([item()], {
      barId: BAR,
      resolveLink: () => undefined,
    });
    expect(marker.data).not.toHaveProperty('linkEntityId');
  });

  it('reads the link back off a click payload, and nothing for a blank one', () => {
    expect(
      readMarkerPayload({ segmentId: 's', barId: BAR, startMs: 5, linkEntityId: 'e-1' })
    ).toEqual({ segmentId: 's', barId: BAR, startMs: 5, linkEntityId: 'e-1' });
    expect(readMarkerPayload({ segmentId: 's', barId: BAR, startMs: 5, linkEntityId: '' })).toEqual(
      {
        segmentId: 's',
        barId: BAR,
        startMs: 5,
      }
    );
  });
});
