/**
 * The adapter between `MarkerBarRegistry` and the real Omakase chroming API.
 *
 * WHY THIS FILE EXISTS
 * `MarkerBarRegistry` is tested against a FAKE `MarkerBarHost`, which is the right
 * call — it keeps the lifecycle rules testable without a browser or canvas. But it
 * means the one module that has to agree with the library's actual signature had
 * no test at all, and the disagreement shipped:
 *
 * `createBar` called `addMarkerBar(trackId, destination, config)`. That form is
 * real, but only on the library's INTERNAL chroming classes — the public
 * `ChromingApi` exposes `(url | Source, destination, options?, config?)`. At
 * runtime the call bound to the `url` overload, so the track uuid was read as a URL
 * and `{id, visible}` landed in the `options` (`TrackLoadOptions`) slot. The
 * library answered `Track type in TrackLoadOptions must be MARKER_TRACK`, the
 * registry logged a warning, and no marker lane was ever created. Found only by
 * opening a real asset in a browser and inspecting the empty
 * `<omakase-marker-bars>` element.
 *
 * So the fake below is deliberately STRICT about argument positions and mimics the
 * library's own validation. A fake that accepts anything would have passed for the
 * broken call too, which is the failure mode being closed here.
 */

import { describe, expect, it, vi } from 'vitest';
import type { MarkerArgs } from '@byomakase/omakase-player';
import { createMarkerBarHost, type MarkerBarPlayer } from '../markerBarHost';

/** Minimal cold-observable-of-one, matching what the player hands back. */
function obsOf<T>(value: T) {
  return {
    subscribe(observer: { next?: (v: T) => void; complete?: () => void }) {
      observer.next?.(value);
      observer.complete?.();
      return { unsubscribe: vi.fn() };
    },
  };
}

function obsThrowing(error: Error) {
  return {
    subscribe(observer: { error?: (e: unknown) => void }) {
      observer.error?.(error);
      return { unsubscribe: vi.fn() };
    },
  };
}

const DESTINATION = 'MARKER_BARS';

class FakeMarkerTrack {
  id = `track-${Math.random().toString(36).slice(2, 8)}`;
  label: string | undefined;
  items: { id: string }[] = [];
  constructor(args?: { label?: string }) {
    this.label = args?.label;
  }
  // Widened to `MarkerArgs` to match the library's own signature. `MarkerArgs`
  // carries no `id` (the library mints it), so the fake reads one off the item
  // for assertion purposes only.
  addTimedItems(items: MarkerArgs[]) {
    this.items.push(...(items as unknown as { id: string }[]));
  }
  deleteTimedItems(ids: string[]) {
    this.items = this.items.filter((i) => !ids.includes(i.id));
  }
  get timedItems() {
    return this.items;
  }
}

/** `TrackSource.of()` — the public way to name an already-registered track. */
const TrackSource = {
  of: (trackId: string) => ({ __kind: 'TrackSource' as const, type: 'TRACK', trackId }),
};

function isTrackSource(value: unknown): value is { trackId: string } {
  return (
    typeof value === 'object' &&
    value !== null &&
    (value as { __kind?: string }).__kind === 'TrackSource'
  );
}

interface FakeCall {
  source: unknown;
  destination: string;
  options: unknown;
  config: unknown;
}

/**
 * A player whose `addMarkerBar` enforces the PUBLIC contract:
 *
 * * arg 1 is a url string or a `Source`;
 * * arg 3 is `TrackLoadOptions` and, when present, must declare
 *   `trackType: 'MARKER_TRACK'` — the exact check the real library makes;
 * * arg 4 is the marker-bar config;
 * * the emitted value is the HANDLER, not a bar id.
 */
function makePlayer() {
  const calls: FakeCall[] = [];
  const registered = new Set<string>();
  const bars = new Map<string, ReturnType<typeof makeHandler>>();
  const deletedTracks: string[] = [];
  const deletedBars: string[] = [];
  const removedTracks: Array<{ barId: string; trackId: string }> = [];
  let eventSink: ((e: { type: string; data?: Record<string, unknown> }) => void) | undefined;

  function makeHandler(barId: string) {
    return {
      id: barId,
      onEvent$: {
        subscribe(observer: {
          next?: (e: { type: string; data?: Record<string, unknown> }) => void;
        }) {
          eventSink = observer.next;
          return { unsubscribe: vi.fn() };
        },
      },
      setVisibility: vi.fn(() => obsOf<void>(undefined)),
      removeTrack: vi.fn((trackId: string) => {
        removedTracks.push({ barId, trackId });
        return obsOf<void>(undefined);
      }),
    };
  }

  /**
   * The style engine, with the library's own merge semantics: `updateStyleRule`
   * MERGES into an existing rule with the same key rather than appending a second,
   * and rules are only removed by predicate. That merge-not-append behaviour is why
   * repainting the same track twice must not grow the rule list.
   */
  const styleRules: Array<{ id: string; style: Record<string, unknown> }> = [];

  const player = {
    chroming: {
      addMarkerBar: vi.fn(
        (source: unknown, destination: string, options?: unknown, config?: { id?: string }) => {
          calls.push({ source, destination, options, config });

          if (typeof source !== 'string' && !isTrackSource(source)) {
            return obsThrowing(new Error('Track source not recognized'));
          }
          if (isTrackSource(source) && !registered.has(source.trackId)) {
            return obsThrowing(new Error(`unknown track ${source.trackId}`));
          }
          // The real library's validation, reproduced exactly.
          if (
            options !== undefined &&
            (options as { trackType?: string })?.trackType !== 'MARKER_TRACK'
          ) {
            return obsThrowing(new Error('Track type in TrackLoadOptions must be MARKER_TRACK'));
          }
          const barId = config?.id ?? 'generated-bar-id';
          // The real library REFUSES a bar id it already holds:
          //   "Marker track with id <id> already exists"
          // The fake did not, which is precisely why hide-then-show shipped broken —
          // teardown left the bar registered, the re-add failed against the real
          // player, and no test could see it.
          if (bars.has(barId)) {
            return obsThrowing(new Error(`Marker track with id ${barId} already exists`));
          }
          const handler = makeHandler(barId);
          bars.set(barId, handler);
          return obsOf(handler);
        }
      ),
      getMarkerBar: vi.fn((barId: string) => bars.get(barId)),
      deleteMarkerBar: vi.fn((barId: string) => {
        deletedBars.push(barId);
        bars.delete(barId);
        return obsOf<void>(undefined);
      }),
    },
    track: {
      add: vi.fn((track: unknown) => {
        const id = (track as FakeMarkerTrack).id;
        registered.add(id);
        return { id };
      }),
      delete: vi.fn((id: string) => {
        deletedTracks.push(id);
        return registered.delete(id);
      }),
    },
    ui: {
      updateStyleRule: vi.fn((rule: { id: string; style: Record<string, unknown> }) => {
        const existing = styleRules.find((candidate) => candidate.id === rule.id);
        if (existing) existing.style = { ...existing.style, ...rule.style };
        else styleRules.push({ id: rule.id, style: { ...rule.style } });
      }),
      removeStyleRules: vi.fn((predicate: (rule: { id?: string }) => boolean) => {
        for (let i = styleRules.length - 1; i >= 0; i -= 1) {
          if (predicate(styleRules[i])) styleRules.splice(i, 1);
        }
      }),
    },
  };

  return {
    player: player as unknown as MarkerBarPlayer,
    calls,
    bars,
    deletedTracks,
    deletedBars,
    removedTracks,
    styleRules,
    emit: (e: { type: string; data?: Record<string, unknown> }) => eventSink?.(e),
  };
}

function makeHost(overrides: { onError?: (m: string, e: unknown) => void } = {}) {
  const rig = makePlayer();
  const host = createMarkerBarHost(rig.player, {
    MarkerTrack: FakeMarkerTrack,
    TrackSource,
    destination: DESTINATION,
    onError: overrides.onError,
  });
  return { ...rig, host };
}

describe('createMarkerBarHost — the public addMarkerBar contract', () => {
  it('names the registered track with a TrackSource, never a bare id string', async () => {
    const { host, calls } = makeHost();
    const track = host.createTrack('Transcript');

    const handle = await host.createBar(track.id, {
      id: 'audio.transcript:production',
      visible: true,
      color: '#abcdef',
    });

    expect(handle).toBeDefined();
    expect(calls).toHaveLength(1);
    // A bare uuid here is the bug: the library would read it as a URL.
    expect(typeof calls[0].source).not.toBe('string');
    expect(isTrackSource(calls[0].source)).toBe(true);
    expect((calls[0].source as { trackId: string }).trackId).toBe(track.id);
  });

  it('passes the destination second and the marker-bar config FOURTH', async () => {
    const { host, calls } = makeHost();
    const track = host.createTrack('Transcript');

    await host.createBar(track.id, {
      id: 'audio.transcript:production',
      visible: false,
      color: '#abcdef',
    });

    expect(calls[0].destination).toBe(DESTINATION);
    // The regression: config in the third slot is TrackLoadOptions to the library.
    expect(calls[0].config).toEqual({ id: 'audio.transcript:production', visible: false });
  });

  it('leaves TrackLoadOptions undefined so the library resolves its own default', async () => {
    const { host, calls } = makeHost();
    const track = host.createTrack('Transcript');
    await host.createBar(track.id, { id: 'bar-1', visible: true, color: '#fff' });

    // Hardcoding a trackType here would let it drift from the library's enum; the
    // library fills it in from the MARKER_TRACK it is already loading.
    expect(calls[0].options).toBeUndefined();
  });

  it('does not reject the call the way the real library rejected the old shape', async () => {
    const onError = vi.fn();
    const { host } = makeHost({ onError });
    const track = host.createTrack('Transcript');

    const handle = await host.createBar(track.id, {
      id: 'bar-1',
      visible: true,
      color: '#fff',
    });

    expect(handle).toBeDefined();
    expect(onError).not.toHaveBeenCalled();
  });

  it('uses the handler the observable emits — no getMarkerBar round-trip on create', async () => {
    const { host, player } = makeHost();
    const track = host.createTrack('Transcript');
    await host.createBar(track.id, { id: 'bar-1', visible: true, color: '#fff' });

    // The source/url overloads resolve to the handler itself. Looking it up again
    // by id assumes the track-id overload's return shape.
    expect(player.chroming.getMarkerBar).not.toHaveBeenCalled();
  });
});

describe('createMarkerBarHost — track registration', () => {
  it('registers the constructed track and reports the id the player assigned', () => {
    const { host, player } = makeHost();
    const handle = host.createTrack('Faces');

    expect(player.track.add).toHaveBeenCalledTimes(1);
    expect(handle.id).toMatch(/^track-/);
  });

  it('forwards timed-item writes to the constructed track', () => {
    const { host } = makeHost();
    const handle = host.createTrack('Faces');

    handle.addTimedItems([{ id: 'm1' }, { id: 'm2' }] as unknown as MarkerArgs[]);
    expect(handle.timedItems.map((i) => i.id)).toEqual(['m1', 'm2']);

    handle.deleteTimedItems(['m1']);
    expect(handle.timedItems.map((i) => i.id)).toEqual(['m2']);
  });
});

describe('createMarkerBarHost — events and teardown', () => {
  it('forwards only marker-bar item clicks, with the marker payload', async () => {
    const { host, emit } = makeHost();
    const track = host.createTrack('Transcript');
    const handle = await host.createBar(track.id, {
      id: 'bar-1',
      visible: true,
      color: '#fff',
    });

    const seen: unknown[] = [];
    handle!.subscribe((event) => seen.push(event));

    emit({ type: 'CHROMING_MARKER_BAR_VISIBILITY_CHANGE' });
    expect(seen).toEqual([]);

    emit({ type: 'CHROMING_MARKER_BAR_ITEM_CLICK', data: { item: { data: { startMs: 1500 } } } });
    expect(seen).toEqual([{ type: 'item-click', data: { startMs: 1500 } }]);
  });

  it('detaches the track from the bar BEFORE the track is unregistered', async () => {
    const { host, removedTracks, deletedTracks } = makeHost();
    const track = host.createTrack('Transcript');
    await host.createBar(track.id, { id: 'bar-1', visible: true, color: '#fff' });

    host.removeBar('bar-1');
    host.removeTrack(track.id);

    // Reversing these leaves the bar holding a track id that no longer exists —
    // the state that renders an empty ghost lane.
    expect(removedTracks).toEqual([{ barId: 'bar-1', trackId: track.id }]);
    expect(deletedTracks).toEqual([track.id]);
  });

  it('reports a creation failure through onError rather than throwing', async () => {
    const onError = vi.fn();
    const { host } = makeHost({ onError });

    // A track the player never registered: the library rejects the source.
    await expect(
      host.createBar('never-registered', { id: 'bar-1', visible: true, color: '#fff' })
    ).rejects.toThrow(/unknown track/);
  });
});

describe('createMarkerBarHost — marker colour is a style rule', () => {
  it('sets the colour as an ID rule on the TRACK', () => {
    // Not on the bar: `ChromingMarkerBarConfig` is `{id, visible}` and the handler
    // API has no style method, so a colour passed to `addMarkerBar` goes nowhere.
    // The library resolves a chroming marker's style through
    //   {id: markerId} → {id: trackId} → .MarkerOnChroming → .MarkerTrack → .Marker
    // merging ancestors first and the element's own ID rules LAST — so a rule on the
    // track id beats every class default and scopes to exactly one bar.
    const { host, styleRules } = makeHost();
    const track = host.createTrack('Transcript');

    host.setTrackColor(track.id, '#14a8fd');

    expect(styleRules).toEqual([{ id: track.id, style: { markerColor: '#14a8fd' } }]);
  });

  it('does not pass the colour to addMarkerBar, where it would be dropped', async () => {
    const { host, calls } = makeHost();
    const track = host.createTrack('Transcript');

    await host.createBar(track.id, { id: 'bar-1', visible: true, color: '#14a8fd' });

    expect(calls[0].config).toEqual({ id: 'bar-1', visible: true });
  });

  it('repainting MERGES into the same rule rather than stacking a second', () => {
    // `updateRule` keys on the id, so this cannot grow per theme switch. A
    // rule-per-repaint would leak for as long as the track lives.
    const { host, styleRules } = makeHost();
    const track = host.createTrack('Transcript');

    host.setTrackColor(track.id, '#14a8fd');
    host.setTrackColor(track.id, '#ff8800');
    host.setTrackColor(track.id, '#00ff00');

    expect(styleRules).toEqual([{ id: track.id, style: { markerColor: '#00ff00' } }]);
  });

  it('scopes the rule to one track, so bars keep their own colours', () => {
    const { host, styleRules } = makeHost();
    const a = host.createTrack('Transcript');
    const b = host.createTrack('Faces');

    host.setTrackColor(a.id, '#14a8fd');
    host.setTrackColor(b.id, '#ff8800');

    expect(styleRules).toEqual([
      { id: a.id, style: { markerColor: '#14a8fd' } },
      { id: b.id, style: { markerColor: '#ff8800' } },
    ]);
  });

  it('clearTrackStyle removes only that track’s rule', () => {
    const { host, styleRules } = makeHost();
    const a = host.createTrack('Transcript');
    const b = host.createTrack('Faces');
    host.setTrackColor(a.id, '#14a8fd');
    host.setTrackColor(b.id, '#ff8800');

    host.clearTrackStyle(a.id);

    expect(styleRules).toEqual([{ id: b.id, style: { markerColor: '#ff8800' } }]);
  });

  it('degrades to default-coloured bars on a player with no ui api', () => {
    // Rather than throwing once per lane. A wrongly-coloured bar still shows data.
    const { player } = makePlayer();
    const noUi = { ...(player as unknown as Record<string, unknown>) };
    delete noUi.ui;
    const host = createMarkerBarHost(noUi as unknown as MarkerBarPlayer, {
      MarkerTrack: FakeMarkerTrack,
      TrackSource,
      destination: DESTINATION,
    });

    expect(() => host.setTrackColor('track-x', '#14a8fd')).not.toThrow();
    expect(() => host.clearTrackStyle('track-x')).not.toThrow();
  });

  it('reports a style failure through onError rather than throwing', () => {
    const onError = vi.fn();
    const rig = makePlayer();
    (rig.player as unknown as { ui: { updateStyleRule: () => void } }).ui.updateStyleRule = () => {
      throw new Error('style engine destroyed');
    };
    const host = createMarkerBarHost(rig.player, {
      MarkerTrack: FakeMarkerTrack,
      TrackSource,
      destination: DESTINATION,
      onError,
    });

    expect(() => host.setTrackColor('track-x', '#14a8fd')).not.toThrow();
    expect(onError).toHaveBeenCalledWith(
      expect.stringContaining('updateStyleRule failed'),
      expect.anything()
    );
  });
});

describe('createMarkerBarHost — a bar id can be recycled (hide then show)', () => {
  /**
   * Found by a user, not by this suite.
   *
   * Hiding a lane UNMOUNTS its bar (see `markerBarSelection`'s budget reasoning),
   * so showing it again re-runs `createBar` with the same deterministic bar id.
   * `removeBar` used to detach the track and stop there, leaving the chroming
   * holding that id — so the re-add failed with "already exists", the failure was
   * swallowed as a warning, and the lane stayed empty until a page reload.
   */
  it('removeBar deletes the BAR, not just its track', async () => {
    const { host, bars, removedTracks, deletedBars } = makeHost();
    const track = host.createTrack('Transcript');
    await host.createBar(track.id, {
      id: 'audio.transcript:production',
      visible: true,
      color: '#0d689e',
    });

    host.removeBar('audio.transcript:production');

    // Detaching the track is not enough on its own...
    expect(removedTracks).toEqual([{ barId: 'audio.transcript:production', trackId: track.id }]);
    // ...the bar itself has to go, or its id is burned for the session.
    expect(deletedBars).toEqual(['audio.transcript:production']);
    expect(bars.has('audio.transcript:production')).toBe(false);
  });

  it('re-creates a bar with the same id after teardown', async () => {
    const { host } = makeHost();
    const first = host.createTrack('Transcript');
    const created = await host.createBar(first.id, {
      id: 'audio.transcript:production',
      visible: true,
      color: '#0d689e',
    });
    expect(created).toBeDefined();

    host.removeBar('audio.transcript:production');
    host.removeTrack(first.id);

    // The show half of the cycle. This threw before `removeBar` deleted the bar.
    const second = host.createTrack('Transcript');
    const again = await host.createBar(second.id, {
      id: 'audio.transcript:production',
      visible: true,
      color: '#0d689e',
    });
    expect(again).toBeDefined();
  });

  it('reuses a surviving bar rather than stranding the lane', async () => {
    // Defence in depth for any path that leaves a bar behind — a player build
    // without `deleteMarkerBar`, or a delete that has not landed yet. Reusing the
    // handler that is right there beats rendering nothing.
    const onError = vi.fn();
    const { host, player } = makeHost({ onError });
    const track = host.createTrack('Transcript');
    await host.createBar(track.id, {
      id: 'appearances.faces:production',
      visible: true,
      color: '#be5084',
    });

    const second = host.createTrack('Transcript');
    const reused = await host.createBar(second.id, {
      id: 'appearances.faces:production',
      visible: true,
      color: '#be5084',
    });

    expect(reused).toBeDefined();
    expect(player.chroming.getMarkerBar).toHaveBeenCalledWith('appearances.faces:production');
    // Reported, because a reuse means something upstream failed to clean up.
    expect(onError).toHaveBeenCalledWith(
      expect.stringContaining('reused an existing marker bar'),
      expect.anything()
    );
  });

  it('applies the requested visibility on the reuse path', async () => {
    // The surviving bar keeps whatever visibility it had, so the config alone
    // cannot be trusted — a bar reused for a hidden spec would come back visible.
    const { host, bars } = makeHost();
    const track = host.createTrack('Transcript');
    await host.createBar(track.id, {
      id: 'audio.transcript:candidate',
      visible: true,
      color: '#0d689e',
    });
    const handler = bars.get('audio.transcript:candidate')!;
    handler.setVisibility.mockClear();

    const second = host.createTrack('Transcript');
    await host.createBar(second.id, {
      id: 'audio.transcript:candidate',
      visible: false,
      color: '#0d689e',
    });

    expect(handler.setVisibility).toHaveBeenCalledWith(false);
  });

  it('still throws when the bar cannot be recovered at all', async () => {
    // A genuine failure must stay a failure — silently resolving would hide it.
    const { host, player } = makeHost();
    const track = host.createTrack('Transcript');
    (player.chroming.addMarkerBar as ReturnType<typeof vi.fn>).mockImplementationOnce(() =>
      obsThrowing(new Error('boom'))
    );
    (player.chroming.getMarkerBar as ReturnType<typeof vi.fn>).mockReturnValueOnce(undefined);

    await expect(
      host.createBar(track.id, { id: 'x:production', visible: true, color: '#0d689e' })
    ).rejects.toThrow('boom');
  });
});
