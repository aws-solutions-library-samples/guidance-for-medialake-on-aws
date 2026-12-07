/**
 * timelineHost tests — temporal conversion, span extraction, and the trim-lane
 * port behavior (creation, echo suppression, drag events) against a fake
 * player/library surface.
 */

import { describe, expect, it, vi } from 'vitest';
import {
  createTimelineHost,
  msToTemporalSeconds,
  temporalSpanToMs,
  type TimelinePlayer,
} from '../timelineHost';

describe('msToTemporalSeconds', () => {
  it('formats milliseconds as seconds with 3 decimals', () => {
    expect(msToTemporalSeconds(0)).toBe('0.000');
    expect(msToTemporalSeconds(1234)).toBe('1.234');
    expect(msToTemporalSeconds(60000)).toBe('60.000');
  });

  it('clamps negatives to zero', () => {
    expect(msToTemporalSeconds(-500)).toBe('0.000');
  });
});

describe('temporalSpanToMs', () => {
  it('parses a span temporal into integer ms', () => {
    expect(temporalSpanToMs({ start: '1.500', end: '9.999' })).toEqual({
      startMs: 1500,
      endMs: 9999,
    });
  });

  it('returns null for missing or non-numeric endpoints', () => {
    expect(temporalSpanToMs(undefined)).toBeNull();
    expect(temporalSpanToMs({ start: '1.0' })).toBeNull();
    expect(temporalSpanToMs({ start: 'x', end: '2' })).toBeNull();
  });
});

// Fakes for the injected library surface

type Listener = (event: { type: string }) => void;

class FakeTrack {
  id = 'trk-1';
  areTimedItemsLocked = false;
  timedItems: Array<{ id: string; temporal?: { start: string; end: string } }> = [];
  private listeners: Listener[] = [];
  private nextId = 1;

  addTimedItems(items: unknown[]) {
    for (const item of items as Array<{ temporal: { start: string; end: string } }>) {
      this.timedItems.push({ id: `m-${this.nextId++}`, temporal: item.temporal });
    }
    this.emit('TIMED_ITEMS_TRACK_ITEMS_ADDED');
  }

  updateTimedItem(id: string, attrs: { temporal?: unknown }) {
    const item = this.timedItems.find((i) => i.id === id);
    if (item && attrs.temporal) item.temporal = attrs.temporal as { start: string; end: string };
    this.emit('TIMED_ITEMS_TRACK_ITEMS_UPDATED');
  }

  /** Simulate a user drag of the span's handles. */
  simulateDrag(startMs: number, endMs: number) {
    const item = this.timedItems[0];
    if (!item) return;
    item.temporal = { start: (startMs / 1000).toFixed(3), end: (endMs / 1000).toFixed(3) };
    this.emit('TIMED_ITEMS_TRACK_ITEMS_UPDATED');
  }

  onEvent$ = {
    subscribe: (observer: { next?: Listener }) => {
      if (observer.next) this.listeners.push(observer.next);
      return { unsubscribe: () => undefined };
    },
  };

  private emit(type: string) {
    this.listeners.forEach((l) => l({ type }));
  }
}

let lastTrack: FakeTrack | null = null;

class FakeLane {
  addedTracks: unknown[] = [];
  addTrack(track: unknown) {
    this.addedTracks.push(track);
  }
}

function makeFakes() {
  /** v1.1-accurate scrubber lane: `style` is getter-only; mutation is setStyle. */
  const scrubberLane = new (class {
    applied: Record<string, unknown>[] = [];
    get style(): Record<string, unknown> {
      return {};
    }
    setStyle(style: Record<string, unknown>) {
      this.applied.push(style);
    }
  })();
  const timeline = {
    addTimelineLane: vi.fn(),
    destroy: vi.fn(),
    getScrubberLane: () => scrubberLane,
  };
  const player: TimelinePlayer = {
    createTimeline: () => ({
      subscribe: (observer: { next?: (t: typeof timeline) => void }) => {
        observer.next?.(timeline);
        return { unsubscribe: () => undefined };
      },
    }),
  };
  const deps = {
    MarkerTrack: class extends FakeTrack {
      constructor() {
        super();
        // eslint-disable-next-line @typescript-eslint/no-this-alias -- test spy capture
        lastTrack = this;
      }
    },
    MarkerTrackLane: FakeLane as never,
    spanType: 'SPAN',
  };
  return { player, deps, timeline, scrubberLane };
}

describe('createTimelineHost', () => {
  it('applies scrubber styling via setStyle (v1.1 style property is getter-only)', async () => {
    const { player, deps, scrubberLane } = makeFakes();
    const host = createTimelineHost(player, deps);
    await host.create({
      htmlElementId: 'tl',
      scrubberStyle: { backgroundFill: '#181822', height: 34 },
    });
    expect(scrubberLane.applied).toEqual([{ backgroundFill: '#181822', height: 34 }]);
  });

  it('creates a timeline, adds a trim lane, and seeds a span marker', async () => {
    const { player, deps, timeline } = makeFakes();
    const host = createTimelineHost(player, deps);
    const handle = await host.create({ htmlElementId: 'tl' });
    const lane = handle.addTrimLane({ description: 'Trim' });

    lane.setSpan({ startMs: 1000, endMs: 5000 });
    expect(timeline.addTimelineLane).toHaveBeenCalledTimes(1);
    expect(lastTrack!.timedItems).toHaveLength(1);
    expect(lane.getSpan()).toEqual({ startMs: 1000, endMs: 5000 });
  });

  it('moves the existing marker on subsequent setSpan calls (no duplicates)', async () => {
    const { player, deps } = makeFakes();
    const handle = await createTimelineHost(player, deps).create({ htmlElementId: 'tl' });
    const lane = handle.addTrimLane();

    lane.setSpan({ startMs: 0, endMs: 4000 });
    lane.setSpan({ startMs: 500, endMs: 3500 });
    expect(lastTrack!.timedItems).toHaveLength(1);
    expect(lane.getSpan()).toEqual({ startMs: 500, endMs: 3500 });
  });

  it('emits drag changes but suppresses echoes of programmatic setSpan', async () => {
    const { player, deps } = makeFakes();
    const handle = await createTimelineHost(player, deps).create({ htmlElementId: 'tl' });
    const lane = handle.addTrimLane();

    const seen: Array<{ startMs: number; endMs: number }> = [];
    lane.onSpanChange((span) => seen.push(span));

    lane.setSpan({ startMs: 0, endMs: 4000 }); // programmatic — no echo
    expect(seen).toHaveLength(0);

    lastTrack!.simulateDrag(1200, 3300); // user drag — emitted
    expect(seen).toEqual([{ startMs: 1200, endMs: 3300 }]);
  });

  it('locks the track when the lane is created locked', async () => {
    const { player, deps } = makeFakes();
    const handle = await createTimelineHost(player, deps).create({ htmlElementId: 'tl' });
    handle.addTrimLane({ locked: true });
    expect(lastTrack!.areTimedItemsLocked).toBe(true);
  });

  it('destroys the underlying timeline exactly once', async () => {
    const { player, deps, timeline } = makeFakes();
    const handle = await createTimelineHost(player, deps).create({ htmlElementId: 'tl' });
    handle.addTrimLane();
    handle.destroy();
    handle.destroy();
    expect(timeline.destroy).toHaveBeenCalledTimes(1);
  });
});
