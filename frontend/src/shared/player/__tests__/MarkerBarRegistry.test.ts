/**
 * MarkerBarRegistry — lifecycle, not rendering.
 *
 * Driven against a fake {@link MarkerBarHost} that records every call, because the
 * properties worth pinning are all about ORDER and CLEANUP, and a real player
 * needs a browser, a canvas and a media element to reach any of them.
 *
 * The three tests that justify this class existing are the epoch guard, the
 * cleanup completeness check, and the reentrancy flag. Each corresponds to a
 * concrete way v1's `useMarkerTrackSync` leaked:
 *
 * - a track resolving for a superseded source overwrote the current one;
 * - a subscription was pushed into an array captured from a stale closure, so the
 *   cleanup that ran held a different array and never unsubscribed;
 * - pending work grew without bound if the track never became ready.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import {
  MarkerBarRegistry,
  MAX_PENDING_MARKER_SETS,
  type MarkerBarHandle,
  type MarkerBarHost,
  type MarkerBarSpec,
  type MarkerTrackHandle,
} from '../MarkerBarRegistry';
import type { MarkerArgs } from '@byomakase/omakase-player';

// Fake host

class FakeTrack implements MarkerTrackHandle {
  readonly items: { id: string; data?: unknown }[] = [];
  readonly added: MarkerArgs[][] = [];
  readonly deleted: string[][] = [];
  private _next = 0;

  constructor(
    readonly id: string,
    readonly label: string
  ) {}

  get timedItems(): ReadonlyArray<{ id: string; data?: unknown }> {
    return this.items;
  }

  addTimedItems(items: MarkerArgs[]): void {
    this.added.push(items);
    // Ids are minted here, and the item's `data` rides along — that pairing is the
    // whole mechanism per-marker colour depends on. Deliberately stored in REVERSE
    // so anything relying on insertion order fails: the library owns this
    // collection and may keep it sorted.
    const minted = items.map((item) => ({ id: `m${this._next++}`, data: item.data }));
    for (const item of minted.reverse()) this.items.push(item);
  }

  deleteTimedItems(ids: string[]): void {
    this.deleted.push(ids);
    for (const id of ids) {
      const index = this.items.findIndex((item) => item.id === id);
      if (index >= 0) this.items.splice(index, 1);
    }
  }
}

class FakeBar implements MarkerBarHandle {
  readonly visibility: boolean[] = [];
  listener: ((event: { type: 'item-click'; data: unknown }) => void) | undefined;
  unsubscribed = 0;

  constructor(readonly barId: string) {}

  setVisibility(visible: boolean): void {
    this.visibility.push(visible);
  }

  subscribe(listener: (event: { type: 'item-click'; data: unknown }) => void): () => void {
    this.listener = listener;
    return () => {
      this.unsubscribed += 1;
      this.listener = undefined;
    };
  }

  /** Simulate the player emitting a click. */
  emitClick(data: unknown): void {
    this.listener?.({ type: 'item-click', data });
  }
}

class FakeHost implements MarkerBarHost {
  readonly tracks: FakeTrack[] = [];
  readonly bars: FakeBar[] = [];
  readonly removedBars: string[] = [];
  readonly removedTracks: string[] = [];
  /** Every `setTrackColor` call, in order — the repaint evidence. */
  readonly colored: Array<{ trackId: string; color: string }> = [];
  /** Tracks whose style rule was dropped. */
  readonly clearedStyles: string[] = [];
  /** When set, `createBar` waits on this before resolving. */
  gate: { promise: Promise<void>; release: () => void } | undefined;
  /** When set, `createBar` resolves to undefined (player accepted, no handler). */
  produceNoHandler = false;
  failCreateTrack = false;
  failCreateBar = false;
  failSetTrackColor = false;
  private _next = 0;

  createTrack(label: string): MarkerTrackHandle {
    if (this.failCreateTrack) throw new Error('createTrack blew up');
    const track = new FakeTrack(`track-${this._next++}`, label);
    this.tracks.push(track);
    return track;
  }

  setTrackColor(trackId: string, color: string): void {
    if (this.failSetTrackColor) throw new Error('setTrackColor blew up');
    this.colored.push({ trackId, color });
  }

  /** Per-marker colour calls, in order — the per-entity canvas colour evidence. */
  readonly markerColored: Array<{ markerId: string; color: string }> = [];
  /** Marker ids whose style rules were dropped. */
  readonly clearedMarkerStyles: string[][] = [];
  failSetMarkerColor = false;

  setMarkerColor(markerId: string, color: string): void {
    if (this.failSetMarkerColor) throw new Error('setMarkerColor blew up');
    this.markerColored.push({ markerId, color });
  }

  /** Every `setMarkerActive` call, in order — the selection-treatment evidence. */
  readonly markerActive: Array<{ markerId: string; active: boolean }> = [];
  failSetMarkerActive = false;
  /**
   * Which ids currently carry an `active: true` rule.
   *
   * Real state rather than a replay of the call log, because clearing a marker's
   * rules removes its `active` flag too — so a log replay would keep reporting a
   * deleted marker as selected, which is precisely the leak these tests check for.
   */
  private readonly _activeIds = new Set<string>();

  setMarkerActive(markerId: string, active: boolean): void {
    if (this.failSetMarkerActive) throw new Error('setMarkerActive blew up');
    this.markerActive.push({ markerId, active });
    if (active) this._activeIds.add(markerId);
    else this._activeIds.delete(markerId);
  }

  /** The ids the player would currently paint as selected. */
  get activeMarkerIds(): string[] {
    return [...this._activeIds];
  }

  clearMarkerStyles(markerIds: readonly string[]): void {
    this.clearedMarkerStyles.push([...markerIds]);
    // Clearing a marker's rules drops every property on them, `active` included —
    // the library matches by id, which is exactly why deselecting a LIVE marker
    // has to write `false` instead of clearing (it would take the colour too).
    for (const id of markerIds) this._activeIds.delete(id);
  }

  clearTrackStyle(trackId: string): void {
    this.clearedStyles.push(trackId);
  }

  async createBar(
    _trackId: string,
    config: { id: string; visible: boolean; color: string }
  ): Promise<MarkerBarHandle | undefined> {
    if (this.gate) await this.gate.promise;
    if (this.failCreateBar) throw new Error('createBar blew up');
    if (this.produceNoHandler) return undefined;
    const bar = new FakeBar(config.id);
    bar.setVisibility(config.visible);
    this.bars.push(bar);
    return bar;
  }

  removeBar(barId: string): void {
    this.removedBars.push(barId);
  }

  removeTrack(trackId: string): void {
    this.removedTracks.push(trackId);
  }

  openGate(): void {
    let release!: () => void;
    const promise = new Promise<void>((resolve) => {
      release = resolve;
    });
    this.gate = { promise, release };
  }

  releaseGate(): void {
    this.gate?.release();
    this.gate = undefined;
  }
}

function spec(over: Partial<MarkerBarSpec> = {}): MarkerBarSpec {
  return {
    id: 'audio.transcript:production',
    label: 'Transcript',
    color: '#14a8fd',
    visible: true,
    ...over,
  };
}

function markers(n: number): MarkerArgs[] {
  return Array.from({ length: n }, (_, i) => ({
    temporal: { type: 'MOMENT', time: String(i) },
    data: { segmentId: `s${i}` },
  })) as unknown as MarkerArgs[];
}

let host: FakeHost;
let onError: ReturnType<typeof vi.fn<(message: string, error: unknown) => void>>;
let onMarkerClick: ReturnType<typeof vi.fn<(data: unknown) => void>>;

function build() {
  return new MarkerBarRegistry({ host, onMarkerClick, onError });
}

beforeEach(() => {
  host = new FakeHost();
  onError = vi.fn<(message: string, error: unknown) => void>();
  onMarkerClick = vi.fn<(data: unknown) => void>();
});

describe('sync — creating and removing bars', () => {
  it('creates a track and a bar per spec', async () => {
    const registry = build();
    await registry.sync([spec()]);
    expect(host.tracks).toHaveLength(1);
    expect(host.tracks[0].label).toBe('Transcript');
    expect(registry.barIds).toEqual(['audio.transcript:production']);
  });

  it('preserves spec order as mount order', async () => {
    // The mount budget takes bars in order, so this is what makes "the most
    // important lanes are the ones that fit" true.
    const registry = build();
    await registry.sync([spec({ id: 'a' }), spec({ id: 'b' }), spec({ id: 'c' })]);
    expect(registry.barIds).toEqual(['a', 'b', 'c']);
  });

  it('removes a bar that leaves the spec list', async () => {
    const registry = build();
    await registry.sync([spec({ id: 'a' }), spec({ id: 'b' })]);
    await registry.sync([spec({ id: 'a' })]);
    expect(registry.barIds).toEqual(['a']);
    expect(host.removedBars).toEqual(['b']);
    expect(host.removedTracks).toHaveLength(1);
  });

  it('does not recreate an unchanged bar', async () => {
    // Recreating would destroy and rebuild every marker on the bar.
    const registry = build();
    await registry.sync([spec()]);
    await registry.sync([spec()]);
    expect(host.tracks).toHaveLength(1);
    expect(host.removedBars).toEqual([]);
  });

  it('recreates a bar whose label changed, CARRYING its markers', async () => {
    // A track's label is fixed at construction, so a rename needs a new track. The
    // marker feed has no reason to re-run for a rename, so the recreated bar came
    // up EMPTY before the markers were carried across.
    const registry = build();
    await registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(3));
    await registry.sync([spec({ label: 'Renamed' })]);

    expect(host.tracks).toHaveLength(2);
    expect(host.tracks[1].label).toBe('Renamed');
    expect(host.tracks[1].added.flat()).toHaveLength(3);
  });

  it('carries markers across a rename that races bar CREATION', async () => {
    // The case the applied-markers path misses. While `createBar` is pending there
    // is no handle, so `setMarkers` queues into `pending` and `lastMarkers` is still
    // empty — and teardown clears `pending`. Reading only `lastMarkers` lost the
    // markers exactly when a rename is most likely: the projection and the bar list
    // arrive together.
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(4));
    host.releaseGate();
    await pending;

    await registry.sync([spec({ label: 'Renamed' })]);

    expect(host.tracks[1].label).toBe('Renamed');
    expect(host.tracks[1].added.flat()).toHaveLength(4);
  });

  it('RESTYLES a bar whose colour changed instead of rebuilding it', async () => {
    // Rebuilding on a theme switch would mean an async `addMarkerBar`, a
    // new event subscription and an epoch race per lane, for a colour change.
    const registry = build();
    await registry.sync([spec()]);
    await registry.sync([spec({ color: '#ffffff' })]);

    expect(host.tracks).toHaveLength(1);
    expect(host.bars).toHaveLength(1);
    expect(registry.colorOf('audio.transcript:production')).toBe('#ffffff');
    expect(host.colored).toEqual([
      { trackId: 'track-0', color: '#14a8fd' },
      { trackId: 'track-0', color: '#ffffff' },
    ]);
  });

  it('re-adds the markers on a restyle, because style resolves at ADD time', async () => {
    // The chroming resolves a marker's colour when the marker is added and never
    // again, so updating the rule alone would change nothing on screen.
    const registry = build();
    await registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(2));
    const addedBefore = host.tracks[0].added.length;

    await registry.sync([spec({ color: '#ffffff' })]);

    expect(host.tracks[0].added.length).toBe(addedBefore + 1);
    expect(host.tracks[0].items).toHaveLength(2);
  });

  it('does not re-add markers when the colour did not change', async () => {
    const registry = build();
    await registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(2));
    const addedBefore = host.tracks[0].added.length;

    await registry.sync([spec()]);

    expect(host.tracks[0].added.length).toBe(addedBefore);
  });

  it('a restyle of a bar with no markers yet touches only the rule', async () => {
    const registry = build();
    await registry.sync([spec()]);
    await registry.sync([spec({ color: '#ffffff' })]);
    expect(host.tracks[0].added).toHaveLength(0);
  });

  it('keeps the bar when the restyle itself fails', async () => {
    // A bar in the wrong colour still shows its data.
    const registry = build();
    await registry.sync([spec()]);
    host.failSetTrackColor = true;
    await registry.sync([spec({ color: '#ffffff' })]);

    expect(registry.barIds).toEqual(['audio.transcript:production']);
    expect(onError).toHaveBeenCalledWith(
      expect.stringContaining('failed to restyle'),
      expect.anything()
    );
  });

  it('toggles visibility WITHOUT recreating', async () => {
    // The whole reason visibility is a property and not a mount decision.
    const registry = build();
    await registry.sync([spec({ visible: true })]);
    await registry.sync([spec({ visible: false })]);
    expect(host.tracks).toHaveLength(1);
    expect(host.bars[0].visibility).toEqual([true, false]);
  });

  it('creates a candidate bar hidden', async () => {
    const registry = build();
    await registry.sync([spec({ id: 'x:candidate', visible: false })]);
    expect(host.bars[0].visibility).toEqual([false]);
  });

  it('handles an empty spec list by removing everything', async () => {
    const registry = build();
    await registry.sync([spec({ id: 'a' })]);
    await registry.sync([]);
    expect(registry.isEmpty).toBe(true);
  });

  it('colours a bar BEFORE its first markers can be added', async () => {
    // Colour is not a bar property (`ChromingMarkerBarConfig` is `{id, visible}`),
    // and the chroming resolves a marker's style at ADD time — so a rule set after
    // the markers landed would leave the first projection painted in the library
    // default.
    const registry = build();
    await registry.sync([spec({ color: '#abcdef' })]);

    expect(host.colored).toEqual([{ trackId: 'track-0', color: '#abcdef' }]);
    expect(registry.colorOf('audio.transcript:production')).toBe('#abcdef');
  });

  it('mounts a bar even if colouring it fails', async () => {
    host.failSetTrackColor = true;
    const registry = build();
    await registry.sync([spec()]);
    expect(registry.barIds).toEqual(['audio.transcript:production']);
    expect(onError).toHaveBeenCalledWith(
      expect.stringContaining('failed to colour'),
      expect.anything()
    );
  });

  it('drops a track’s style rule on teardown', async () => {
    // Style rules live in a list the library never prunes, and a track is created
    // per bar per source — so this is a per-source-switch leak if it is missed.
    const registry = build();
    await registry.sync([spec()]);
    await registry.sync([]);
    expect(host.clearedStyles).toEqual(['track-0']);
  });

  it('drops every style rule on dispose', async () => {
    const registry = build();
    await registry.sync([spec({ id: 'a' }), spec({ id: 'b' })]);
    registry.dispose();
    expect(host.clearedStyles).toEqual(['track-0', 'track-1']);
  });
});

describe('epoch guard', () => {
  it('a bar resolving AFTER a source switch does not attach', async () => {
    // The v1 defect: `createMarkerTrack` wrote its ref unconditionally, so a late
    // track from generation N overwrote N+1's.
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);

    registry.bumpEpoch(); // the source switched while the bar was being created

    host.releaseGate();
    await pending;

    // The late bar left nothing subscribed and nothing mounted.
    expect(registry.isEmpty).toBe(true);
    expect(host.removedBars).toContain('audio.transcript:production');
    expect(host.removedTracks).toHaveLength(1);
  });

  it('a late bar does not subscribe, so it cannot leak a listener', async () => {
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);
    registry.bumpEpoch();
    host.releaseGate();
    await pending;
    // Created, then immediately released — the subscription is undone.
    expect(host.bars[0].listener).toBeUndefined();
  });

  it('a late bar cannot deliver a click to the new asset', async () => {
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);
    registry.bumpEpoch();
    host.releaseGate();
    await pending;

    host.bars[0].emitClick({ segmentId: 'stale' });
    expect(onMarkerClick).not.toHaveBeenCalled();
  });

  it('stops creating the REST of a batch when the epoch moves mid-loop', async () => {
    // Otherwise the loop keeps building bars for an asset nobody is watching.
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec({ id: 'a' }), spec({ id: 'b' }), spec({ id: 'c' })]);
    registry.bumpEpoch();
    host.releaseGate();
    await pending;
    expect(registry.isEmpty).toBe(true);
    // Only the first spec got as far as a track before the guard tripped.
    expect(host.tracks).toHaveLength(1);
  });

  it('bumpEpoch increments monotonically', () => {
    const registry = build();
    const first = registry.bumpEpoch();
    expect(registry.bumpEpoch()).toBe(first + 1);
  });

  it('a sync that is not superseded still attaches normally', async () => {
    // The guard must not be so eager that the happy path stops working.
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);
    host.releaseGate();
    await pending;
    expect(registry.barIds).toEqual(['audio.transcript:production']);
    host.bars[0].emitClick({ segmentId: 's1' });
    expect(onMarkerClick).toHaveBeenCalledWith({ segmentId: 's1' });
  });
});

describe('cleanup', () => {
  it('dispose leaves zero bars, tracks and subscriptions', async () => {
    const registry = build();
    await registry.sync([spec({ id: 'a' }), spec({ id: 'b' })]);
    registry.dispose();

    expect(registry.isEmpty).toBe(true);
    expect(host.removedBars.sort()).toEqual(['a', 'b']);
    expect(host.removedTracks).toHaveLength(2);
    expect(host.bars.every((bar) => bar.unsubscribed === 1)).toBe(true);
  });

  it('dispose bumps the epoch BEFORE tearing down', async () => {
    // Sequence, not just steps: a creation in flight must not re-register a bar
    // behind the teardown.
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);
    const before = registry.epoch;
    registry.dispose();
    expect(registry.epoch).toBeGreaterThan(before);
    host.releaseGate();
    await pending;
    expect(registry.isEmpty).toBe(true);
  });

  it('is idempotent', async () => {
    const registry = build();
    await registry.sync([spec()]);
    registry.dispose();
    const removed = host.removedBars.length;
    registry.dispose();
    expect(host.removedBars.length).toBe(removed);
  });

  it('ignores work submitted after dispose', async () => {
    const registry = build();
    await registry.sync([spec()]);
    registry.dispose();

    await registry.sync([spec({ id: 'new' })]);
    registry.setMarkers('audio.transcript:production', markers(2));
    registry.setVisible('audio.transcript:production', true);

    expect(registry.isEmpty).toBe(true);
  });

  it('a click after dispose is not delivered', async () => {
    const registry = build();
    await registry.sync([spec()]);
    const bar = host.bars[0];
    registry.dispose();
    bar.emitClick({ segmentId: 's1' });
    expect(onMarkerClick).not.toHaveBeenCalled();
  });

  it('keeps tearing down when one unsubscribe throws', async () => {
    // One bad bar must not orphan the others.
    const registry = build();
    await registry.sync([spec({ id: 'a' }), spec({ id: 'b' })]);
    host.bars[0].subscribe = () => () => {
      throw new Error('unsubscribe blew up');
    };
    // Re-attach so the throwing unsubscribe is the one held.
    await registry.sync([spec({ id: 'a', label: 'A2' }), spec({ id: 'b' })]);
    registry.dispose();
    expect(registry.isEmpty).toBe(true);
  });
});

describe('setMarkers', () => {
  it('clears existing items before adding — there is no removeAllMarkers', async () => {
    const registry = build();
    await registry.sync([spec()]);
    const track = host.tracks[0];

    registry.setMarkers('audio.transcript:production', markers(2));
    expect(track.added[0]).toHaveLength(2);

    registry.setMarkers('audio.transcript:production', markers(3));
    // The second application deleted the two it had added first.
    expect(track.deleted[0]).toHaveLength(2);
    expect(track.added[1]).toHaveLength(3);
  });

  it('does not call delete when the track is already empty', async () => {
    const registry = build();
    await registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(1));
    expect(host.tracks[0].deleted).toEqual([]);
  });

  it('accepts an empty set as "clear this bar"', async () => {
    const registry = build();
    await registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(2));
    registry.setMarkers('audio.transcript:production', []);
    expect(host.tracks[0].items).toHaveLength(0);
  });

  it('ignores an unknown bar id', async () => {
    const registry = build();
    await registry.sync([spec()]);
    expect(() => registry.setMarkers('nope', markers(1))).not.toThrow();
  });

  it('queues a set that arrives mid-creation and applies it once ready', async () => {
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(2));
    expect(host.tracks[0].added).toEqual([]); // nothing to apply to yet

    host.releaseGate();
    await pending;
    expect(host.tracks[0].added[0]).toHaveLength(2);
  });

  it('bounds the queue and keeps the NEWEST set', async () => {
    // v1's `pendingOps` grew forever if the track never became ready. And the
    // newest projection is the correct one, so older sets are dropped rather than
    // applied and immediately overwritten.
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);

    registry.setMarkers('audio.transcript:production', markers(1));
    registry.setMarkers('audio.transcript:production', markers(2));
    registry.setMarkers('audio.transcript:production', markers(3));

    host.releaseGate();
    await pending;

    expect(host.tracks[0].added).toHaveLength(1);
    expect(host.tracks[0].added[0]).toHaveLength(3);
    expect(MAX_PENDING_MARKER_SETS).toBe(1);
  });

  it('does not apply a queued set to a superseded bar', async () => {
    const registry = build();
    host.openGate();
    const pending = registry.sync([spec()]);
    registry.setMarkers('audio.transcript:production', markers(2));
    registry.bumpEpoch();
    host.releaseGate();
    await pending;
    expect(host.tracks[0].added).toEqual([]);
  });

  it('reports a failure without throwing at the caller', async () => {
    const registry = build();
    await registry.sync([spec()]);
    host.tracks[0].addTimedItems = () => {
      throw new Error('canvas exploded');
    };
    expect(() => registry.setMarkers('audio.transcript:production', markers(1))).not.toThrow();
    expect(onError).toHaveBeenCalled();
  });
});

describe('reentrancy', () => {
  it('a click emitted DURING a programmatic write is not user intent', async () => {
    // Programmatic changes echo back as events. Treated as a gesture, the handler
    // would write again — a loop ending in a stack overflow.
    const registry = build();
    await registry.sync([spec()]);
    const bar = host.bars[0];
    const track = host.tracks[0];

    track.addTimedItems = () => {
      expect(registry.isApplyingProjection).toBe(true);
      bar.emitClick({ segmentId: 'echo' });
    };

    registry.setMarkers('audio.transcript:production', markers(1));
    expect(onMarkerClick).not.toHaveBeenCalled();
  });

  it('clears the flag even when the write throws', async () => {
    // A stuck flag would silently deafen the registry to every later click.
    const registry = build();
    await registry.sync([spec()]);
    host.tracks[0].addTimedItems = () => {
      throw new Error('boom');
    };
    registry.setMarkers('audio.transcript:production', markers(1));

    expect(registry.isApplyingProjection).toBe(false);
    host.bars[0].emitClick({ segmentId: 's1' });
    expect(onMarkerClick).toHaveBeenCalled();
  });

  it('guards a visibility write the same way', async () => {
    const registry = build();
    await registry.sync([spec()]);
    const bar = host.bars[0];
    bar.setVisibility = () => {
      bar.emitClick({ segmentId: 'echo' });
    };
    registry.setVisible('audio.transcript:production', false);
    expect(onMarkerClick).not.toHaveBeenCalled();
    expect(registry.isApplyingProjection).toBe(false);
  });
});

describe('host failures', () => {
  it('a failing createTrack skips the bar and reports it', async () => {
    const registry = build();
    host.failCreateTrack = true;
    await registry.sync([spec()]);
    expect(registry.isEmpty).toBe(true);
    expect(onError).toHaveBeenCalled();
  });

  it('a failing createBar tears the track back down', async () => {
    // Otherwise the track stays registered with the player forever — a leak with
    // no visible bar to hint at it.
    const registry = build();
    host.failCreateBar = true;
    await registry.sync([spec()]);
    expect(registry.isEmpty).toBe(true);
    expect(host.removedTracks).toHaveLength(1);
    expect(onError).toHaveBeenCalled();
  });

  it('a bar with no handler is torn down, not left as a husk', async () => {
    // An unmanageable bar that later syncs keep believing in is worse than none.
    const registry = build();
    host.produceNoHandler = true;
    await registry.sync([spec()]);
    expect(registry.isEmpty).toBe(true);
    expect(host.removedTracks).toHaveLength(1);
  });

  it('one failing bar does not stop the others in the batch', async () => {
    const registry = build();
    let calls = 0;
    const realCreate = host.createTrack.bind(host);
    host.createTrack = (label: string) => {
      calls += 1;
      if (calls === 1) throw new Error('first one fails');
      return realCreate(label);
    };
    await registry.sync([spec({ id: 'a' }), spec({ id: 'b' })]);
    expect(registry.barIds).toEqual(['b']);
  });
});

describe('setMarkers before the bar exists', () => {
  /**
   * The marker feeds are driven by the SELECTION, not by the registry, so a feed
   * can resolve while `sync` is still awaiting `createBar` for an EARLIER spec —
   * bars are created one at a time. This used to drop the markers permanently: the
   * feed's effect keys on `[registry, bar.id, items]`, and none of those change
   * when the bar finally registers, so nothing pushed again. It showed up on
   * a test deployment as a lane that rendered empty on first visit and correctly after a
   * refresh.
   */
  it('adopts markers pushed before the bar is registered', async () => {
    const registry = build();
    const first = spec({ id: 'bar-a', label: 'A' });
    const second = spec({ id: 'bar-b', label: 'B' });

    host.openGate();
    const syncing = registry.sync([first, second]);

    // `bar-b` does not exist yet — `bar-a` is still being created.
    expect(registry.barIds).toEqual(['bar-a']);
    registry.setMarkers('bar-b', markers(3));

    host.releaseGate();
    await syncing;

    const trackB = host.tracks.find((t) => t.label === 'B')!;
    expect(trackB.added).toHaveLength(1);
    expect(trackB.added[0]).toHaveLength(3);
  });

  it('keeps only the newest projection for an unregistered bar', async () => {
    const registry = build();
    host.openGate();
    const syncing = registry.sync([spec({ id: 'bar-a' }), spec({ id: 'bar-b', label: 'B' })]);

    registry.setMarkers('bar-b', markers(2));
    registry.setMarkers('bar-b', markers(5));

    host.releaseGate();
    await syncing;

    const trackB = host.tracks.find((t) => t.label === 'B')!;
    expect(trackB.added).toHaveLength(1);
    expect(trackB.added[0]).toHaveLength(5);
  });

  it('drops buffered markers for a bar that is no longer wanted', async () => {
    const registry = build();
    // Buffer for a bar, then sync a selection that excludes it.
    registry.setMarkers('bar-gone', markers(4));
    await registry.sync([spec({ id: 'bar-a' })]);

    expect(registry.barIds).toEqual(['bar-a']);
    // Re-adding it later must NOT resurrect a stale projection from a lane the
    // user had hidden.
    await registry.sync([spec({ id: 'bar-a' }), spec({ id: 'bar-gone', label: 'Gone' })]);
    const gone = host.tracks.find((t) => t.label === 'Gone')!;
    expect(gone.added).toEqual([]);
  });

  it('buffers nothing once disposed', async () => {
    const registry = build();
    await registry.sync([spec()]);
    registry.dispose();

    registry.setMarkers('anything', markers(2));
    expect(registry.isEmpty).toBe(true);
  });

  it('clears the buffer on dispose', async () => {
    const registry = build();
    host.openGate();
    const syncing = registry.sync([spec({ id: 'bar-a' }), spec({ id: 'bar-b', label: 'B' })]);
    registry.setMarkers('bar-b', markers(3));

    registry.dispose();
    host.releaseGate();
    await syncing;

    expect(registry.isEmpty).toBe(true);
  });
});

describe('provisional bars are painted differently', () => {
  /**
   * A user opened a lane's draft and could not tell it from the approved content:
   * on the canvas a candidate bar painted the IDENTICAL colour at the identical
   * opacity, so an unapproved version and a published one were the same bar twice.
   * R6.1 exists to prevent exactly that misreading in QC.
   */
  it('ghosts the candidate colour while keeping its hue', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });

    await registry.sync([
      spec({ id: 'ns:production', color: 'rgb(13, 104, 158)' }),
      spec({ id: 'ns:candidate', color: 'rgb(13, 104, 158)', provisional: true }),
    ]);

    const [production, candidate] = host.colored;
    expect(production.color).toBe('rgb(13, 104, 158)');
    // Same hue — a different one would read as a different lane.
    expect(candidate.color).toBe('rgba(13, 104, 158, 0.45)');
    expect(candidate.color).not.toBe(production.color);
  });

  it('keeps the treatment across a theme repaint', async () => {
    // The treatment lives in one place precisely so a restyle cannot drop it —
    // a candidate that turns solid on a theme switch is the same defect again.
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:candidate', color: '#0d689e', provisional: true })]);
    host.colored.length = 0;

    await registry.sync([spec({ id: 'ns:candidate', color: '#14a8fd', provisional: true })]);

    expect(host.colored.map((c) => c.color)).toEqual(['rgba(20, 168, 253, 0.45)']);
  });

  it('leaves a non-provisional bar untouched', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production', color: '#14a8fd' })]);
    expect(host.colored).toEqual([{ trackId: 'track-0', color: '#14a8fd' }]);
  });
});

describe('per-entity marker colour reaches the canvas', () => {
  /**
   * The Segment Metadata tab was coloured per entity first, and stopped there, so a
   * lane with two speakers showed two colours in the tab and ONE on the bar for the
   * same rows. Task 41 recorded that as unreachable — "the only per-marker handle is
   * a minted uuid" — but the track exposes `timedItems`, so the ids are readable
   * straight after adding.
   */
  const withColor = (segmentId: string, entityColor?: string): MarkerArgs =>
    ({
      temporal: { type: 'MOMENT', time: '1' },
      data: entityColor ? { segmentId, barId: 'ns:production', entityColor } : { segmentId },
      label: segmentId,
    }) as unknown as MarkerArgs;

  it('gives each entity its own marker rule', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production', color: '#be5084' })]);

    registry.setMarkers('ns:production', [
      withColor('s1', 'rgb(175, 229, 250)'),
      withColor('s2', 'rgb(39, 120, 119)'),
      withColor('s3', 'rgb(175, 229, 250)'),
    ]);

    expect(host.markerColored).toHaveLength(3);
    // Two entities, two colours — the thing the bar could not previously express.
    expect(new Set(host.markerColored.map((c) => c.color))).toEqual(
      new Set(['rgb(175, 229, 250)', 'rgb(39, 120, 119)'])
    );
  });

  it('matches markers by segmentId, not by insertion order', async () => {
    // `FakeTrack` deliberately stores minted items in reverse. Index-based pairing
    // would paint s1's colour onto s3's marker and nobody would notice until a
    // library version sorted the collection.
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production', color: '#be5084' })]);

    registry.setMarkers('ns:production', [
      withColor('s1', 'rgb(1, 1, 1)'),
      withColor('s2', 'rgb(2, 2, 2)'),
    ]);

    const track = host.tracks[0];
    const idOf = (segmentId: string) =>
      track.items.find((i) => (i.data as { segmentId?: string })?.segmentId === segmentId)!.id;
    expect(host.markerColored).toEqual(
      expect.arrayContaining([
        { markerId: idOf('s1'), color: 'rgb(1, 1, 1)' },
        { markerId: idOf('s2'), color: 'rgb(2, 2, 2)' },
      ])
    );
  });

  it('leaves uncoloured markers on the lane colour', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production', color: '#be5084' })]);

    registry.setMarkers('ns:production', [withColor('s1'), withColor('s2', 'rgb(9, 9, 9)')]);

    // Only the one that asked for a colour gets a rule; the track rule covers the rest.
    expect(host.markerColored).toEqual([{ markerId: expect.any(String), color: 'rgb(9, 9, 9)' }]);
  });

  it('does no per-marker work at all for a lane with no entity colours', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production', color: '#be5084' })]);

    registry.setMarkers('ns:production', [withColor('s1'), withColor('s2')]);

    expect(host.markerColored).toEqual([]);
    expect(host.clearedMarkerStyles).toEqual([]);
  });

  it('drops the previous set’s rules when markers are replaced', async () => {
    // The library never prunes its rule list, and a lane re-projects on every
    // refetch — one leaked rule per marker per refetch is a much higher count than
    // the per-track leak `clearTrackStyle` already guards.
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production', color: '#be5084' })]);

    registry.setMarkers('ns:production', [withColor('s1', 'rgb(1, 1, 1)')]);
    const firstId = host.markerColored[0].markerId;

    registry.setMarkers('ns:production', [withColor('s2', 'rgb(2, 2, 2)')]);

    expect(host.clearedMarkerStyles).toContainEqual([firstId]);
  });

  it('drops the rules on teardown too', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production', color: '#be5084' })]);
    registry.setMarkers('ns:production', [withColor('s1', 'rgb(1, 1, 1)')]);
    const painted = host.markerColored[0].markerId;

    await registry.sync([]);

    expect(host.clearedMarkerStyles).toContainEqual([painted]);
  });

  it('keeps the lane when one marker’s colour fails', async () => {
    // A marker in the wrong colour is cosmetic; losing the projection is not.
    const host = new FakeHost();
    host.failSetMarkerColor = true;
    const onError = vi.fn();
    const registry = new MarkerBarRegistry({ host, onError });
    await registry.sync([spec({ id: 'ns:production', color: '#be5084' })]);

    registry.setMarkers('ns:production', [withColor('s1', 'rgb(1, 1, 1)')]);

    expect(host.tracks[0].items).toHaveLength(1);
    expect(onError).toHaveBeenCalledWith(
      expect.stringContaining('failed to colour marker'),
      expect.anything()
    );
  });
});

describe('the selected marker is marked on the canvas', () => {
  /**
   * Clicking a marker used to seek and produce NO canvas feedback at all — verified
   * on a test deployment, where `.active-marker` stayed at zero after a click because the
   * library never sets the flag itself. Selection is entirely the app's to drive.
   *
   * The treatment is `active`, not a colour, on purpose: colour carries the lane's
   * token and the per-entity hue, so recolouring the selected marker would stop it
   * saying which lane and which person it belongs to.
   */
  const seg = (segmentId: string): MarkerArgs =>
    ({
      temporal: { type: 'MOMENT', time: '1' },
      data: { segmentId, barId: 'ns:production' },
      label: segmentId,
    }) as unknown as MarkerArgs;

  const idOf = (host: FakeHost, segmentId: string): string =>
    host.tracks[0].items.find((i) => (i.data as { segmentId?: string })?.segmentId === segmentId)!
      .id;

  it('flags the marker whose segmentId matches, not the one at that index', async () => {
    // `FakeTrack` stores minted items in REVERSE, so an index-based lookup would
    // mark the wrong marker — the same trap per-entity colour has to avoid.
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production' })]);
    registry.setMarkers('ns:production', [seg('s1'), seg('s2'), seg('s3')]);

    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });

    expect(host.activeMarkerIds).toEqual([idOf(host, 's1')]);
  });

  it('moves the flag, leaving exactly one marker selected', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production' })]);
    registry.setMarkers('ns:production', [seg('s1'), seg('s2')]);

    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });
    registry.setSelection({ barId: 'ns:production', segmentId: 's2' });

    expect(host.activeMarkerIds).toEqual([idOf(host, 's2')]);
    // Deselect writes `false` rather than dropping the rule: the per-entity COLOUR
    // rule is keyed on the same marker id, and clearing by id would take it too.
    expect(host.markerActive).toEqual([
      { markerId: idOf(host, 's1'), active: true },
      { markerId: idOf(host, 's1'), active: false },
      { markerId: idOf(host, 's2'), active: true },
    ]);
  });

  it('clears the flag when the selection is dropped', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production' })]);
    registry.setMarkers('ns:production', [seg('s1')]);

    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });
    registry.setSelection(null);

    expect(host.activeMarkerIds).toEqual([]);
  });

  it('ignores a repeat of the current selection', async () => {
    // The panel re-renders on every playhead tick. Re-applying would append a style
    // rule per tick to a list the library never prunes.
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production' })]);
    registry.setMarkers('ns:production', [seg('s1')]);

    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });
    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });
    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });

    expect(host.markerActive).toHaveLength(1);
  });

  it('re-marks the selection after a refetch mints new marker ids', async () => {
    // A lane re-projects on every refetch, which deletes and re-adds every marker.
    // Without re-resolving, the treatment would sit on a marker that no longer
    // exists while the panel still showed the row as selected.
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production' })]);
    registry.setMarkers('ns:production', [seg('s1'), seg('s2')]);
    registry.setSelection({ barId: 'ns:production', segmentId: 's2' });
    const before = idOf(host, 's2');

    registry.setMarkers('ns:production', [seg('s1'), seg('s2')]);
    const after = idOf(host, 's2');

    expect(after).not.toBe(before);
    expect(host.activeMarkerIds).toEqual([after]);
    // The dead marker's flag is CLEARED with its other rules, not left behind as a
    // `false` — a stale rule per lane per refetch is exactly the kind of unpruned
    // growth `clearMarkerStyles` exists to prevent.
    expect(host.clearedMarkerStyles.flat()).toContain(before);
  });

  it('holds a selection for a lane that is not mounted yet', async () => {
    // A selection can name a lane the budget has deferred or the reader has hidden.
    // That is a normal state, so the selection is kept and applied when the markers
    // arrive rather than discarded.
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production' })]);

    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });
    expect(host.activeMarkerIds).toEqual([]);

    registry.setMarkers('ns:production', [seg('s1')]);
    expect(host.activeMarkerIds).toEqual([idOf(host, 's1')]);
  });

  it('does not mark a segment id belonging to a different bar', async () => {
    const host = new FakeHost();
    const registry = new MarkerBarRegistry({ host });
    await registry.sync([spec({ id: 'ns:production' }), spec({ id: 'ns:candidate' })]);
    registry.setMarkers('ns:production', [seg('s1')]);

    registry.setSelection({ barId: 'ns:candidate', segmentId: 's1' });

    expect(host.activeMarkerIds).toEqual([]);
  });

  it('survives a host that throws while marking', async () => {
    const onError = vi.fn();
    const host = new FakeHost();
    host.failSetMarkerActive = true;
    const registry = new MarkerBarRegistry({ host, onError });
    await registry.sync([spec({ id: 'ns:production' })]);
    registry.setMarkers('ns:production', [seg('s1')]);

    registry.setSelection({ barId: 'ns:production', segmentId: 's1' });

    expect(onError).toHaveBeenCalledWith(
      expect.stringContaining('failed to select marker'),
      expect.anything()
    );
  });
});
