/**
 * `useMarkerBars` — the click seam.
 *
 * The player owns the click and the Segment Metadata tab owns the editor, so the
 * only thing connecting them is what this hook writes into the store. Driven
 * against a fake {@link MarkerBarHost} because a real player needs a browser, a
 * canvas and a media element to emit anything.
 *
 * The two properties worth pinning:
 *
 * 1. A click **seeks AND selects** — the selection is not a write, and the seek
 *    must not be lost by adding one.
 * 2. `release` **clears** the selection. The player calls it before it lets go of
 *    the media, so a selection naming a row on the OLD asset cannot survive a
 *    source switch and point the editor at a row the new source does not have.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import type { MarkerArgs } from '@byomakase/omakase-player';
import type {
  MarkerBarHandle,
  MarkerBarHost,
  MarkerTrackHandle,
} from '@/shared/player/MarkerBarRegistry';
import type { MarkerBar } from '../../api/segments';

const barsQueryMock = vi.fn();
vi.mock('../../api/segments', async () => {
  const actual = await vi.importActual<typeof import('../../api/segments')>('../../api/segments');
  return { ...actual, useMarkerBars: () => barsQueryMock() };
});

import { useMarkerBars } from '../useMarkerBars';
import {
  useAssetDetailActions,
  useSelectedMarker,
  type MarkerSelection,
} from '../../store/assetDetailStore';

// Fake host — just enough to create one bar and emit a click on it.

class FakeTrack implements MarkerTrackHandle {
  readonly items: { id: string }[] = [];
  constructor(
    readonly id: string,
    readonly label: string
  ) {}
  get timedItems(): ReadonlyArray<{ id: string }> {
    return this.items;
  }
  addTimedItems(items: MarkerArgs[]): void {
    for (let i = 0; i < items.length; i += 1) this.items.push({ id: `m${i}` });
  }
  deleteTimedItems(): void {}
}

class FakeBar implements MarkerBarHandle {
  listener: ((event: { type: 'item-click'; data: unknown }) => void) | undefined;
  constructor(readonly barId: string) {}
  setVisibility(): void {}
  subscribe(listener: (event: { type: 'item-click'; data: unknown }) => void): () => void {
    this.listener = listener;
    return () => {
      this.listener = undefined;
    };
  }
  emitClick(data: unknown): void {
    this.listener?.({ type: 'item-click', data });
  }
}

class FakeHost implements MarkerBarHost {
  readonly bars: FakeBar[] = [];
  private _next = 0;
  createTrack(label: string): MarkerTrackHandle {
    return new FakeTrack(`track-${this._next++}`, label);
  }
  setTrackColor(): void {}
  setMarkerColor(): void {}
  /** Recorded so a test can assert which marker the canvas is treating as selected. */
  readonly markerActive: Array<{ markerId: string; active: boolean }> = [];
  setMarkerActive(markerId: string, active: boolean): void {
    this.markerActive.push({ markerId, active });
  }
  clearMarkerStyles(): void {}
  clearTrackStyle(): void {}
  async createBar(
    _trackId: string,
    config: { id: string; visible: boolean; color: string }
  ): Promise<MarkerBarHandle | undefined> {
    const bar = new FakeBar(config.id);
    this.bars.push(bar);
    return bar;
  }
  removeBar(): void {}
  removeTrack(): void {}
}

const BAR_ID = 'audio.transcript:production';

function bar(): MarkerBar {
  return {
    id: BAR_ID,
    namespace: 'audio.transcript',
    alias: 'production',
    visibilityKey: 'audio.transcript',
    label: 'Transcript',
    group: 'Audio',
    order: 1,
    version: 3,
    colorToken: 'speech',
    colorOverride: null,
    markerCount: 2,
    flattenedCount: 0,
    levels: null,
    editable: true,
    editEndpoint: 'assets/ast-1/segments',
    editableFields: ['label', 'notes'],
    defaultVisible: true,
  };
}

let host: FakeHost;
let onSeek: ReturnType<typeof vi.fn<(seconds: number) => void>>;

/**
 * Mount the hook plus the store readers it feeds, in one render tree.
 *
 * `assetId` is explicit rather than defaulted: a default parameter also applies to
 * an explicitly-passed `undefined`, which would silently turn the "no asset" test
 * into another "ast-1" test.
 */
function mount(assetId: string | undefined) {
  return renderHook(() => ({
    markerBars: useMarkerBars({ assetId, host, onSeek, enabled: true }),
    selected: useSelectedMarker(assetId),
  }));
}

beforeEach(() => {
  host = new FakeHost();
  onSeek = vi.fn<(seconds: number) => void>();
  barsQueryMock.mockReturnValue({ data: [bar()], isLoading: false });
  const { result } = renderHook(() => useAssetDetailActions());
  act(() => result.current.clearMarkerSelection());
});

afterEach(() => {
  const { result } = renderHook(() => useAssetDetailActions());
  act(() => result.current.clearMarkerSelection());
  barsQueryMock.mockReset();
});

/** Wait for the registry's async bar creation to settle. */
async function settle() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe('useMarkerBars — marker click', () => {
  it('seeks to the marker AND selects it', async () => {
    const { result } = mount('ast-1');
    await settle();

    act(() => {
      host.bars[0].emitClick({ segmentId: 'seg-1', barId: BAR_ID, startMs: 13_000 });
    });

    // Seek is in SECONDS and survives the selection being added.
    expect(onSeek).toHaveBeenCalledWith(13);
    expect(result.current.selected).toEqual<MarkerSelection>({
      assetId: 'ast-1',
      barId: BAR_ID,
      segmentId: 'seg-1',
      startMs: 13_000,
      origin: 'player',
    });
  });

  it('ignores a click whose payload is not a projected marker', async () => {
    // Konva emits on chrome the projection never wrote data onto; selecting on
    // one would open an editor with no row behind it.
    const { result } = mount('ast-1');
    await settle();

    act(() => host.bars[0].emitClick({ nothing: true }));

    expect(onSeek).not.toHaveBeenCalled();
    expect(result.current.selected).toBeNull();
  });

  it('selects nothing when there is no asset to attribute it to', async () => {
    // A selection is only meaningful against an asset — `useSelectedMarker`
    // compares on it. Recording one with no asset would put a value in the store
    // that no reader can ever match, and that the next asset would inherit.
    const { result } = mount(undefined);
    await settle();

    act(() => {
      host.bars[0].emitClick({ segmentId: 'seg-1', barId: BAR_ID, startMs: 13_000 });
    });

    // The seek still happens: moving the playhead needs no asset id.
    expect(onSeek).toHaveBeenCalledWith(13);
    expect(result.current.selected).toBeNull();
    // And nothing was stashed for a later asset to pick up.
    const { result: other } = renderHook(() => useSelectedMarker('ast-1'));
    expect(other.current).toBeNull();
  });

  it('release() clears the selection so it cannot outlive the media', async () => {
    const { result } = mount('ast-1');
    await settle();

    act(() => {
      host.bars[0].emitClick({ segmentId: 'seg-1', barId: BAR_ID, startMs: 13_000 });
    });
    expect(result.current.selected).not.toBeNull();

    act(() => result.current.markerBars.release());

    expect(result.current.selected).toBeNull();
  });

  it('unmounting the player leaves no selection behind', async () => {
    // No explicit `release()` — that is the point. The test above already covers
    // release; this one has to fail if UNMOUNT alone leaves the selection in the
    // store, which is what it used to do.
    const { result, unmount } = mount('ast-1');
    await settle();

    act(() => {
      host.bars[0].emitClick({ segmentId: 'seg-1', barId: BAR_ID, startMs: 13_000 });
    });
    expect(result.current.selected).not.toBeNull();

    unmount();

    const { result: after } = renderHook(() => useSelectedMarker('ast-1'));
    expect(after.current).toBeNull();
  });
});

describe('useMarkerBars — overlayLanes', () => {
  it('mounts no lane bars on the chroming when the lanes are drawn elsewhere', async () => {
    const { result } = renderHook(() =>
      useMarkerBars({ assetId: 'ast-1', host, onSeek, enabled: true, overlayLanes: false })
    );
    await settle();
    expect(host.bars).toHaveLength(0);
    // The selection is still computed: the timeline reads the same visibility.
    expect(result.current.selection.specs.map((s) => s.id)).toEqual([BAR_ID]);
  });
});
