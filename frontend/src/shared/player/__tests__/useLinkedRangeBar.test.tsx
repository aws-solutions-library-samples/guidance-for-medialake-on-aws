/**
 * `useLinkedRangeBar` — the linked range on the theme's scrubber, driven against a fake
 * `MarkerBarHost` that records every call.
 *
 * The property worth pinning is the reload fix: Omakase clears the scrubber's markers on
 * every main media load, an in-place reload included, so a new `mediaLoadId` must remove
 * the old bar, create a new one and push the markers again.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { MarkerArgs } from '@byomakase/omakase-player';
import type { MarkerBarHandle, MarkerBarHost, MarkerTrackHandle } from '../MarkerBarRegistry';
import { LINKED_RANGE_BAR_ID, type SearchMatchSpan } from '../searchMatchBar';
import { useLinkedRangeBar, type UseLinkedRangeBarOptions } from '../useLinkedRangeBar';

// The app targets ES2020, which has no `Array.prototype.at`.
const lastOf = <T,>(xs: readonly T[] | undefined): T | undefined => xs?.[xs.length - 1];

vi.mock('@/utils/logger', () => ({ logger: { debug: vi.fn(), warn: vi.fn(), error: vi.fn() } }));

class FakeTrack implements MarkerTrackHandle {
  readonly items: { id: string; data?: unknown }[] = [];
  readonly added: MarkerArgs[][] = [];
  private next = 0;
  constructor(readonly id: string) {}
  get timedItems() {
    return this.items;
  }
  addTimedItems(items: MarkerArgs[]): void {
    this.added.push(items);
    for (const item of items)
      this.items.push({ id: `${this.id}-m${this.next++}`, data: item.data });
  }
  deleteTimedItems(ids: string[]): void {
    for (const id of ids) {
      const index = this.items.findIndex((item) => item.id === id);
      if (index >= 0) this.items.splice(index, 1);
    }
  }
}

class FakeBar implements MarkerBarHandle {
  listener: ((event: { type: 'item-click'; data: unknown }) => void) | undefined;
  setVisibility(): void {}
  subscribe(listener: (event: { type: 'item-click'; data: unknown }) => void) {
    this.listener = listener;
    return () => {
      this.listener = undefined;
    };
  }
}

class FakeHost implements MarkerBarHost {
  readonly tracks: FakeTrack[] = [];
  readonly bars: FakeBar[] = [];
  readonly removedBars: string[] = [];
  private next = 0;
  createTrack(): MarkerTrackHandle {
    const track = new FakeTrack(`track-${this.next++}`);
    this.tracks.push(track);
    return track;
  }
  setTrackColor(): void {}
  setMarkerColor(): void {}
  setMarkerActive(): void {}
  clearMarkerStyles(): void {}
  clearTrackStyle(): void {}
  async createBar(): Promise<MarkerBarHandle | undefined> {
    const bar = new FakeBar();
    this.bars.push(bar);
    return bar;
  }
  removeBar(barId: string): void {
    this.removedBars.push(barId);
  }
  removeTrack(): void {}
}

const span: SearchMatchSpan = {
  startSeconds: 162,
  endSeconds: 351,
  parts: [
    { startSeconds: 162, endSeconds: 240 },
    { startSeconds: 300, endSeconds: 351 },
  ],
  kind: 'interview',
};

let host: FakeHost;
const onSeek = vi.fn();

function setup(overrides: Partial<UseLinkedRangeBarOptions> = {}) {
  const initialProps: UseLinkedRangeBarOptions = {
    progressHost: host,
    span,
    label: 'Interview',
    offsetSeconds: 6,
    enabled: true,
    mediaLoadId: 1,
    onSeek,
    ...overrides,
  };
  return renderHook((props: UseLinkedRangeBarOptions) => useLinkedRangeBar(props), {
    initialProps,
  });
}

const startsOf = (markers: MarkerArgs[] | undefined) =>
  (markers ?? []).map((m) => (m.temporal as { start: string }).start);

beforeEach(() => {
  host = new FakeHost();
  onSeek.mockClear();
});

describe('useLinkedRangeBar', () => {
  it('draws nothing while disabled', async () => {
    setup({ enabled: false });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(host.bars).toHaveLength(0);
    expect(host.tracks).toHaveLength(0);
  });

  it('draws nothing without a host', async () => {
    setup({ progressHost: null });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(host.bars).toHaveLength(0);
  });

  it('once enabled, creates one bar and pushes the parts in player time', async () => {
    setup();
    await waitFor(() => expect(host.bars).toHaveLength(1));
    await waitFor(() => expect(startsOf(lastOf(lastOf(host.tracks)?.added))).toHaveLength(2));
    expect(startsOf(lastOf(lastOf(host.tracks)?.added))).toEqual(['168.000', '306.000']);
  });

  it('seeks to the unshifted part start on a marker click', async () => {
    setup();
    await waitFor(() => expect(host.bars[0]?.listener).toBeDefined());
    host.bars[0].listener?.({
      type: 'item-click',
      data: { segmentId: LINKED_RANGE_BAR_ID, barId: LINKED_RANGE_BAR_ID, startMs: 300_000 },
    });
    expect(onSeek).toHaveBeenCalledWith(300);
  });

  it('rebuilds the bar and re-pushes the markers after a reload (new mediaLoadId)', async () => {
    const view = setup();
    await waitFor(() => expect(host.bars).toHaveLength(1));
    await waitFor(() => expect(host.tracks[0]?.added.length).toBeGreaterThan(0));

    view.rerender({
      progressHost: host,
      span,
      label: 'Interview',
      offsetSeconds: 6,
      enabled: true,
      mediaLoadId: 2,
      onSeek,
    });

    await waitFor(() => expect(host.bars).toHaveLength(2));
    expect(host.removedBars).toContain(LINKED_RANGE_BAR_ID);
    await waitFor(() => expect(lastOf(host.tracks)?.added.length).toBeGreaterThan(0));
    expect(lastOf(host.tracks)).not.toBe(host.tracks[0]);
    expect(startsOf(lastOf(lastOf(host.tracks)?.added))).toEqual(['168.000', '306.000']);
  });

  it('re-pushes the markers when the offset changes', async () => {
    const view = setup();
    await waitFor(() => expect(host.tracks[0]?.added.length).toBeGreaterThan(0));

    view.rerender({
      progressHost: host,
      span,
      label: 'Interview',
      offsetSeconds: 10,
      enabled: true,
      mediaLoadId: 1,
      onSeek,
    });

    await waitFor(() =>
      expect(startsOf(lastOf(lastOf(host.tracks)?.added))).toEqual(['172.000', '310.000'])
    );
  });

  it('removes the bar when the span goes away', async () => {
    const view = setup();
    await waitFor(() => expect(host.bars).toHaveLength(1));

    view.rerender({
      progressHost: host,
      span: null,
      label: 'Interview',
      offsetSeconds: 6,
      enabled: true,
      mediaLoadId: 1,
      onSeek,
    });

    await waitFor(() => expect(host.removedBars).toContain(LINKED_RANGE_BAR_ID));
  });

  it('disposes on unmount', async () => {
    const view = setup();
    await waitFor(() => expect(host.bars).toHaveLength(1));
    view.unmount();
    expect(host.removedBars).toContain(LINKED_RANGE_BAR_ID);
  });
});

describe('useLinkedRangeBar — guest joins', () => {
  const guestSpan: SearchMatchSpan = {
    startSeconds: 200,
    endSeconds: 351,
    rangeStartSeconds: 162,
    guestJoinsSeconds: 200,
    parts: [{ startSeconds: 162, endSeconds: 351 }],
    kind: 'interview',
  };
  const lastPush = (): MarkerArgs[] => lastOf(lastOf(host.tracks)?.added) ?? [];

  it('pushes a guest-joins moment after the range markers, in player time', async () => {
    setup({ span: guestSpan, guestLabel: 'Guest joins' });
    await waitFor(() => expect(lastPush()).toHaveLength(2));
    const [range, guest] = lastPush();
    expect((range.temporal as { start: string }).start).toBe('168.000');
    expect(guest.temporal).toEqual({ type: 'MOMENT', time: '206.000' });
    expect(guest.label).toBe('Guest joins');
    expect((guest.data as { kind?: string }).kind).toBe('guest-joins');
  });

  it('draws no guest mark for a span without one', async () => {
    setup({ guestLabel: 'Guest joins' });
    await waitFor(() => expect(lastPush()).toHaveLength(2));
    expect(lastPush().every((m) => (m.data as { kind?: string }).kind === undefined)).toBe(true);
  });

  it('falls back to the range label without a guest label', async () => {
    setup({ span: guestSpan });
    await waitFor(() => expect(lastPush()).toHaveLength(2));
    expect(lastPush()[1].label).toBe('Interview');
  });

  it("seeks to the guest's first turn on a click on the mark", async () => {
    setup({ span: guestSpan, guestLabel: 'Guest joins' });
    await waitFor(() => expect(lastPush()).toHaveLength(2));
    host.bars[0].listener?.({ type: 'item-click', data: lastPush()[1].data });
    expect(onSeek).toHaveBeenCalledWith(200);
  });
});
