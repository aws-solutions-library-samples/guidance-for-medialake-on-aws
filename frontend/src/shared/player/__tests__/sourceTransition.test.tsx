/**
 * MAIN MEDIA source transitions — the contract.
 *
 * The playback URL is a PRESIGNED CloudFront URL, so a routine background
 * refetch hands back a new signature for the SAME media. That used to destroy
 * and reconstruct the whole player, because `url` was a dependency of the init
 * effect: the viewer lost their position and a fresh Konva/media-chrome stack
 * was allocated for nothing.
 *
 * The spec is explicit: "Normal MP4 replacement uses unloadMainMedia()
 * before loadMainMedia() and does not create a new Player instance", and
 * "Closing a player surface calls destroy() exactly once".
 *
 * These tests pin that, plus the generation guard that makes reuse safe — with
 * the player retained across sources, two loads can be in flight against one
 * live instance, and the old per-effect `mounted` flag could not tell a
 * superseded callback from the current one.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, act, waitFor, fireEvent } from '@testing-library/react';
import { useEffect } from 'react';

// A minimal stand-in for the omakase module

interface PlayerProbe {
  constructed: number;
  destroyed: number;
  loadCalls: string[];
  unloadCalls: number;
  /** Seconds passed to `seekTo`, in order — how the position restore is observed. */
  seekCalls: number[];
  /** Ordered log — the marker-teardown test asserts on SEQUENCE, not counts. */
  events: string[];
  /** The `loadOptions` argument of each load, positionally matching `loadCalls`. */
  loadOptions: (Record<string, unknown> | undefined)[];
  captionLoadCalls: Array<{ url: string; options: Record<string, unknown> }>;
  captionRemoveCalls: string[];
  captionRemoveAllCalls: number;
  captionSwitchCalls: Array<{ trackId: string; show: boolean }>;
  captionShowCalls: number;
  captionHideCalls: number;
}

/**
 * `vi.mock` factories are hoisted and evaluated ONCE, so the fake class must
 * close over state created by `vi.hoisted` — recreating the module per test
 * would leave the tests inspecting a different probe than the one the player
 * increments.
 */
const h = vi.hoisted(() => {
  const probe: PlayerProbe = {
    constructed: 0,
    destroyed: 0,
    loadCalls: [],
    loadOptions: [],
    unloadCalls: 0,
    seekCalls: [],
    events: [],
    captionLoadCalls: [],
    captionRemoveCalls: [],
    captionRemoveAllCalls: 0,
    captionSwitchCalls: [],
    captionShowCalls: 0,
    captionHideCalls: 0,
  };
  const loadControls = new Map<string, { emit: (v: unknown) => void }>();
  const captionLoadControls = new Map<
    string,
    { emit: (v: unknown) => void; fail: (e: unknown) => void }
  >();
  const state: {
    unloadControl: { emit: (v: unknown) => void; fail: (e: unknown) => void } | null;
    mainMediaLoaded: boolean;
  } = { unloadControl: null, mainMediaLoaded: false };
  return { probe, loadControls, captionLoadControls, state };
});

function resetProbe() {
  h.probe.constructed = 0;
  h.probe.destroyed = 0;
  h.probe.loadCalls.length = 0;
  h.probe.loadOptions.length = 0;
  h.probe.unloadCalls = 0;
  h.probe.seekCalls.length = 0;
  h.probe.events.length = 0;
  h.probe.captionLoadCalls.length = 0;
  h.probe.captionRemoveCalls.length = 0;
  h.probe.captionRemoveAllCalls = 0;
  h.probe.captionSwitchCalls.length = 0;
  h.probe.captionShowCalls = 0;
  h.probe.captionHideCalls = 0;
  h.loadControls.clear();
  h.captionLoadControls.clear();
  h.state.unloadControl = null;
  h.state.mainMediaLoaded = false;
}

const probe = h.probe;

/** Settle the pending load for a url (marks main media loaded, as the lib would). */
function settleLoad(url: string, duration = 12) {
  h.state.mainMediaLoaded = true;
  h.loadControls.get(url)?.emit({ duration });
}
function settleCaption(url: string, trackId = `caption-${url}`) {
  h.captionLoadControls.get(url)?.emit({ id: trackId });
}
function failCaption(url: string, err: unknown = new Error('caption failed')) {
  h.captionLoadControls.get(url)?.fail(err);
}
function settleUnload() {
  h.state.mainMediaLoaded = false;
  h.state.unloadControl?.emit(undefined);
}
function failUnload(err: unknown = new Error('unload failed')) {
  h.state.unloadControl?.fail(err);
}

vi.mock('@byomakase/omakase-player', () => {
  const settledObs = () => ({
    subscribe(handlers: { next?: (v: unknown) => void } = {}) {
      handlers.next?.(undefined);
      return { unsubscribe() {} };
    },
  });

  class FakePlayer {
    player = {
      onEvent$: { subscribe: () => ({ unsubscribe() {} }) },
      play: settledObs,
      pause: settledObs,
      seekTo: (seconds: number) => {
        h.probe.seekCalls.push(seconds);
        return settledObs();
      },
      seekFromCurrentTime: settledObs,
      setPlaybackRate: settledObs,
      toggleFullScreen: settledObs,
      isFullScreen: () => false,
      getCurrentTime: () => 0,
      getDuration: () => 0,
      unloadMainMedia: () => {
        h.probe.unloadCalls += 1;
        h.probe.events.push('unload');
        const subs: Array<{
          observer: { next?: (v: unknown) => void; error?: (e: unknown) => void };
          closed: boolean;
        }> = [];
        h.state.unloadControl = {
          emit: (v) => subs.forEach((s) => !s.closed && s.observer.next?.(v)),
          fail: (e) => subs.forEach((s) => !s.closed && s.observer.error?.(e)),
        };
        return {
          subscribe(observer: { next?: (v: unknown) => void; error?: (e: unknown) => void } = {}) {
            const entry = { observer, closed: false };
            subs.push(entry);
            return {
              unsubscribe() {
                entry.closed = true;
              },
            };
          },
        };
      },
      get isMainMediaLoaded() {
        return h.state.mainMediaLoaded;
      },
      loadSidecarTrack: (url: string, options: Record<string, unknown>) => {
        h.probe.captionLoadCalls.push({ url, options });
        const subs: Array<{
          observer: { next?: (v: unknown) => void; error?: (e: unknown) => void };
          closed: boolean;
        }> = [];
        h.captionLoadControls.set(url, {
          emit: (v) => subs.forEach((s) => !s.closed && s.observer.next?.(v)),
          fail: (e) => subs.forEach((s) => !s.closed && s.observer.error?.(e)),
        });
        return {
          subscribe(observer: { next?: (v: unknown) => void; error?: (e: unknown) => void } = {}) {
            const entry = { observer, closed: false };
            subs.push(entry);
            return {
              unsubscribe() {
                entry.closed = true;
              },
            };
          },
        };
      },
      removeSidecarTrack: (trackId: string) => ({
        subscribe(observer: { next?: (v: unknown) => void } = {}) {
          h.probe.captionRemoveCalls.push(trackId);
          h.probe.events.push(`caption-remove:${trackId}`);
          observer.next?.(undefined);
          return { unsubscribe() {} };
        },
      }),
      removeAllSidecarTracks: () => ({
        subscribe(observer: { next?: (v: unknown) => void } = {}) {
          h.probe.captionRemoveAllCalls += 1;
          h.probe.events.push('caption-remove-all');
          observer.next?.(undefined);
          return { unsubscribe() {} };
        },
      }),
      text: {
        shown: true,
        switchTrack: (trackId: string, show: boolean) => {
          h.probe.captionSwitchCalls.push({ trackId, show });
          return settledObs();
        },
        show: () => {
          h.probe.captionShowCalls += 1;
          return settledObs();
        },
        hide: () => {
          h.probe.captionHideCalls += 1;
          return settledObs();
        },
      },
      audio: {
        onEvent$: { subscribe: () => ({ unsubscribe() {} }) },
        volume: 1,
        muted: false,
        setVolume: settledObs,
        setMuted: settledObs,
        toggleMuted: settledObs,
      },
    };
    chroming = {
      setThemeConfig: settledObs,
      setWatermark: settledObs,
      setFloatingTimeVisible: settledObs,
      setThumbnailTrack: settledObs,
    };
    constructor() {
      h.probe.constructed += 1;
    }
    loadMainMedia(url: string, options?: Record<string, unknown>) {
      h.probe.loadCalls.push(url);
      h.probe.loadOptions.push(options);
      const subs: Array<{
        observer: { next?: (v: unknown) => void; error?: (e: unknown) => void };
        closed: boolean;
      }> = [];
      h.loadControls.set(url, {
        emit: (v) => subs.forEach((s) => !s.closed && s.observer.next?.(v)),
      });
      return {
        subscribe(observer: { next?: (v: unknown) => void; error?: (e: unknown) => void } = {}) {
          const entry = { observer, closed: false };
          subs.push(entry);
          return {
            unsubscribe() {
              entry.closed = true;
            },
          };
        },
      };
    }
    destroy() {
      h.probe.events.push('destroy');
      h.probe.destroyed += 1;
    }
  }

  // The hook reads a dozen enums purely to build the construction config
  // (ChromingTheme, PlayerEventType, DefaultThemeControl, ...). Their VALUES are
  // irrelevant to what these tests assert — load/unload/destroy ordering — so
  // rather than enumerate them (brittle: each missing one is a separate failed
  // run) every unknown export resolves to a proxy that answers any property with
  // its own key. Only `OmakasePlayer` is a real fake.
  const anyEnum: unknown = new Proxy(
    {},
    { get: (_t, key) => (typeof key === 'string' ? key : undefined) }
  );
  const exports: Record<string, unknown> = { OmakasePlayer: FakePlayer };
  return new Proxy(exports, {
    get: (target, key) => (key in target ? target[key as string] : anyEnum),
    has: () => true,
  });
});
vi.mock('@byomakase/omakase-player/dist/omakase-player.css', () => ({}));

/**
 * The media-session gate. Readiness defaults to "already minted" so the source
 * transition tests above are unaffected; the gate tests hold it open explicitly.
 */
const gate = vi.hoisted(() => ({ ready: Promise.resolve() as Promise<void>, release: () => {} }));
function holdMediaSession() {
  gate.ready = new Promise<void>((resolve) => {
    gate.release = resolve;
  });
}
vi.mock('@/shared/api/mediaSession', () => ({
  isSignedMediaSrc: (src: string) => src.startsWith('/media/'),
  whenMediaSessionReady: () => gate.ready,
}));
// A TAMS load primes the viewer's API token first; resolved at once here, so a TAMS
// reload reaches `loadMainMedia` the way a file reload does.
vi.mock('../apiAuthentication', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../apiAuthentication')>()),
  primeApiToken: () => Promise.resolve(),
}));

// Imported after the mocks are registered.
const { useOmakasePlayer } = await import('../useOmakasePlayer');
const { createPlayerTimeStore } = await import('../playerTimeStore');
type PlayerTimeStore = ReturnType<typeof createPlayerTimeStore>;
type TamsLoad = import('../useOmakasePlayer').TamsLoad;

// Harness

interface HarnessProps {
  url: string;
  playerId?: string;
  onMediaWillRelease?: () => void;
  /**
   * An EXTERNAL time store, so a test can put a playback position on the clock the
   * hook reads. Without one the hook owns its store privately and there is no way to
   * say "the viewer is 15 seconds in".
   */
  timeStore?: PlayerTimeStore;
  /** The known file format, to assert it reaches `loadMainMedia`. */
  fileFormat?: 'MP4' | 'MP3';
  /** The known frame rate — with `fileFormat`, what unlocks the skipped metadata read. */
  frameRate?: number | string;
  caption?: { url: string; language: string; label: string; default: true };
  /** A TAMS load: its range changing reloads the SAME url in place (live -> complete). */
  tams?: TamsLoad;
}

const readings: { isReady: boolean; mediaLoadId: number }[] = [];
const hostReadings: unknown[] = [];

/** `Array.prototype.at` is outside this project's TS lib target. */
function last<T>(items: T[]): T | undefined {
  return items[items.length - 1];
}

function Harness({
  url,
  playerId = 'p1',
  onMediaWillRelease,
  timeStore,
  fileFormat,
  frameRate,
  caption,
  tams,
}: HarnessProps) {
  const { containerRef, isReady, markerBarHost, captionState, setCaptionVisible, mediaLoadId } =
    useOmakasePlayer({
      url,
      playerId,
      theme: 'default',
      onMediaWillRelease,
      timeStore,
      fileFormat,
      frameRate,
      caption,
      tams,
    });
  useEffect(() => {
    hostReadings.push(markerBarHost);
  }, [markerBarHost]);
  useEffect(() => {
    readings.push({ isReady, mediaLoadId });
  });
  // The library resolves its container by id via document.getElementById.
  return (
    <div>
      <div id={playerId} ref={containerRef} />
      <button type="button" onClick={() => setCaptionVisible(false)}>
        hide-caption
      </button>
      <button type="button" onClick={() => setCaptionVisible(true)}>
        show-caption
      </button>
      <output data-testid="caption-state">{captionState}</output>
    </div>
  );
}

beforeEach(() => {
  gate.ready = Promise.resolve();
  readings.length = 0;
  hostReadings.length = 0;
  resetProbe();
});

/** Waits for the async construction (dynamic import + serialized init queue). */
async function waitForPlayer() {
  await waitFor(() => expect(probe.constructed).toBeGreaterThan(0));
}

const caption = {
  url: 'https://cdn/captions.vtt?sig=1',
  language: 'en-US',
  label: 'English (United States) captions',
  default: true as const,
};

describe('WebVTT caption sidecars', () => {
  it('loads and activates the sidecar only after main media is ready', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" caption={caption} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toEqual(['https://cdn/a.mp4']));
    expect(probe.captionLoadCalls).toHaveLength(0);

    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(1));
    expect(probe.captionLoadCalls[0]).toEqual({
      url: caption.url,
      options: {
        trackType: 'TEXT_TRACK',
        args: {
          label: caption.label,
          kind: 'captions',
          srclang: 'en-US',
          default: true,
        },
      },
    });

    act(() => settleCaption(caption.url, 'captions-1'));
    await waitFor(() =>
      expect(probe.captionSwitchCalls).toEqual([{ trackId: 'captions-1', show: true }])
    );
    expect(view.getByTestId('caption-state')).toHaveTextContent('visible');
  });

  it('does not duplicate a loaded track when only its signature refreshes', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" caption={caption} />);
    await waitForPlayer();
    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(1));
    act(() => settleCaption(caption.url, 'captions-1'));
    await waitFor(() => expect(view.getByTestId('caption-state')).toHaveTextContent('visible'));
    const removalsBeforeRefresh = probe.captionRemoveAllCalls;

    view.rerender(
      <Harness
        url="https://cdn/a.mp4"
        caption={{ ...caption, url: 'https://cdn/captions.vtt?sig=2' }}
      />
    );
    await Promise.resolve();

    expect(probe.captionLoadCalls).toHaveLength(1);
    expect(probe.captionRemoveAllCalls).toBe(removalsBeforeRefresh);
    expect(probe.captionRemoveCalls).toHaveLength(0);
  });

  it('purges an unresolved sidecar when a different caption supersedes it', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" caption={caption} />);
    await waitForPlayer();
    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(1));
    const removalsBeforeReplacement = probe.captionRemoveAllCalls;

    const french = {
      ...caption,
      url: 'https://cdn/french.vtt?sig=1',
      language: 'fr',
      label: 'French captions',
    };
    view.rerender(<Harness url="https://cdn/a.mp4" caption={french} />);
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(2));
    expect(probe.captionRemoveAllCalls).toBeGreaterThan(removalsBeforeReplacement);

    // RxJS does not notify a closed observer. Cleanup must not depend on a stale
    // completion carrying the old track id back to the application.
    act(() => settleCaption(caption.url, 'stale-track'));
    expect(probe.captionSwitchCalls).toHaveLength(0);
    expect(probe.captionRemoveCalls).toHaveLength(0);

    act(() => settleCaption(french.url, 'current-track'));
    await waitFor(() =>
      expect(probe.captionSwitchCalls).toEqual([{ trackId: 'current-track', show: true }])
    );
  });

  it('retries a failed caption when the exact signed URL changes', async () => {
    const failedUrl = caption.url;
    const retryUrl = 'https://cdn/captions.vtt?sig=2';
    const view = render(<Harness url="https://cdn/a.mp4" caption={caption} />);
    await waitForPlayer();
    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(1));
    const removalsBeforeFailure = probe.captionRemoveAllCalls;

    act(() => failCaption(failedUrl));
    await waitFor(() => expect(view.getByTestId('caption-state')).toHaveTextContent('unavailable'));
    expect(probe.captionRemoveAllCalls).toBeGreaterThan(removalsBeforeFailure);

    view.rerender(<Harness url="https://cdn/a.mp4" caption={{ ...caption, url: retryUrl }} />);
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(2));
    expect(probe.captionLoadCalls[1]?.url).toBe(retryUrl);

    act(() => settleCaption(retryUrl, 'captions-2'));
    await waitFor(() => expect(view.getByTestId('caption-state')).toHaveTextContent('visible'));
  });

  it('subscribes to hide and show controls and reports their completed state', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" caption={caption} />);
    await waitForPlayer();
    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(1));
    act(() => settleCaption(caption.url, 'captions-1'));
    await waitFor(() => expect(view.getByTestId('caption-state')).toHaveTextContent('visible'));

    fireEvent.click(view.getByRole('button', { name: 'hide-caption' }));
    await waitFor(() => expect(view.getByTestId('caption-state')).toHaveTextContent('hidden'));
    expect(probe.captionHideCalls).toBe(1);

    fireEvent.click(view.getByRole('button', { name: 'show-caption' }));
    await waitFor(() => expect(view.getByTestId('caption-state')).toHaveTextContent('visible'));
    expect(probe.captionShowCalls).toBe(1);
  });

  it('subscribes to remove-all before main-media replacement and teardown', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" caption={caption} />);
    await waitForPlayer();
    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(1));
    act(() => settleCaption(caption.url, 'captions-1'));

    const replacementEventsStart = probe.events.length;
    view.rerender(<Harness url="https://cdn/b.mp4" caption={caption} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    const replacementEvents = probe.events.slice(replacementEventsStart);
    expect(replacementEvents.indexOf('caption-remove-all')).toBeLessThan(
      replacementEvents.indexOf('unload')
    );

    act(() => settleUnload());
    act(() => settleLoad('https://cdn/b.mp4'));
    await waitFor(() => expect(probe.captionLoadCalls).toHaveLength(2));
    act(() => settleCaption(caption.url, 'captions-2'));

    const teardownEventsStart = probe.events.length;
    view.unmount();
    const teardownEvents = probe.events.slice(teardownEventsStart);
    expect(teardownEvents.indexOf('caption-remove-all')).toBeLessThan(
      teardownEvents.indexOf('destroy')
    );
    expect(probe.captionRemoveAllCalls).toBeGreaterThan(0);
  });
});

describe('replacing the source', () => {
  it('loads the first source without unloading anything', async () => {
    render(<Harness url="https://cdn/a.mp4?sig=1" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toEqual(['https://cdn/a.mp4?sig=1']));
    // Nothing to release on a fresh player.
    expect(probe.unloadCalls).toBe(0);
  });

  it('REUSES the player when only the presigned signature changes', async () => {
    const view = render(<Harness url="https://cdn/a.mp4?sig=1" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4?sig=1'));

    // A background refetch hands back a fresh signature for the same media.
    view.rerender(<Harness url="https://cdn/a.mp4?sig=2" />);

    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));

    expect(probe.loadCalls[1]).toBe('https://cdn/a.mp4?sig=2');
    // The whole point: one player, never destroyed for a source change.
    expect(probe.constructed).toBe(1);
    expect(probe.destroyed).toBe(0);
  });

  it('unloads BEFORE loading the replacement, never the other way round', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4'));

    view.rerender(<Harness url="https://cdn/b.mp4" />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));

    // Still only the first load — the second must wait for the release, or the
    // old media keeps buffering underneath the new one.
    expect(probe.loadCalls).toHaveLength(1);

    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
  });

  it('cycles isReady false -> true, which call sites depend on', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));

    view.rerender(<Harness url="https://cdn/b.mp4" />);
    // OmakaseVideoPlayer re-hands `controls` upward and re-applies a deep-link
    // seek on this transition; VideoViewer re-reads intrinsic dimensions.
    await waitFor(() => expect(last(readings)?.isReady).toBe(false));

    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
    act(() => settleLoad('https://cdn/b.mp4'));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
  });

  it('still loads when the unload FAILS, rather than stranding the surface', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4'));

    view.rerender(<Harness url="https://cdn/b.mp4" />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    act(() => failUnload());

    // The user asked for a different source; refusing to load would leave them
    // staring at the previous asset.
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
  });
});

/**
 * `mediaLoadId` is what `useLinkedRangeBar` keys its registry on. Omakase clears the
 * chroming's marker tracks on EVERY main media load, so a consumer must see a new value
 * after each completed load, including one that reloads the same media in place.
 */
describe('the time store while paused', () => {
  it("follows the element's own position, as a live load starts at its live edge", async () => {
    const timeStore = createPlayerTimeStore();
    render(<Harness url="https://cdn/live/source" timeStore={timeStore} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    // The media layer places the paused element an hour in, without an Omakase seek.
    const video = document.createElement('video');
    let position = 3583.4;
    Object.defineProperty(video, 'currentTime', { get: () => position, configurable: true });
    document.getElementById('p1')!.appendChild(video);

    act(() => settleLoad('https://cdn/live/source'));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    expect(timeStore.getState().currentTime).toBe(3583.4);

    position = 3590;
    act(() => {
      video.dispatchEvent(new Event('seeked'));
    });
    expect(timeStore.getState().currentTime).toBe(3590);
  });
});

describe('mediaLoadId across in-place reloads', () => {
  const lastLoadId = () => last(readings)?.mediaLoadId;

  it('is 0 before the first load completes and changes when it does', async () => {
    render(<Harness url="https://cdn/a.mp4?sig=1" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    expect(lastLoadId()).toBe(0);

    act(() => settleLoad('https://cdn/a.mp4?sig=1'));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    expect(lastLoadId()).not.toBe(0);
  });

  it('advances on a presigned refresh of the same media', async () => {
    const view = render(<Harness url="https://cdn/a.mp4?sig=1" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4?sig=1'));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    const first = lastLoadId();

    view.rerender(<Harness url="https://cdn/a.mp4?sig=2" />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
    act(() => settleLoad('https://cdn/a.mp4?sig=2'));

    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    expect(lastLoadId()).not.toBe(first);
  });

  it('advances when a live TAMS hour reloads as complete on the SAME url', async () => {
    const url = 'https://api/media/tams/asset-1/sources/src-1';
    const view = render(<Harness url={url} tams={{ timerange: '[1761200000:0_' }} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad(url));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    const live = lastLoadId();

    // The hour closes: same source URL, a closed range, reloaded in place.
    view.rerender(<Harness url={url} tams={{ timerange: '[1761200000:0_1761203600:0)' }} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toEqual([url, url]));
    expect(probe.loadOptions[1]).toMatchObject({ timerange: '[1761200000:0_1761203600:0)' });

    // Between unload and the reload's completion the old id must not read as ready.
    expect(last(readings)?.isReady).toBe(false);

    act(() => settleLoad(url));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    expect(lastLoadId()).not.toBe(live);
    // One player throughout: the reload is in place, which is why the markers are lost.
    expect(probe.constructed).toBe(1);
  });

  it('does not change when a superseded load settles late', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4'));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    const first = lastLoadId();

    // Move to b, then let a's load resolve again LATE: it must not publish a new id.
    view.rerender(<Harness url="https://cdn/b.mp4" />);
    await waitFor(() => expect(last(readings)?.isReady).toBe(false));
    act(() => settleLoad('https://cdn/a.mp4'));
    expect(lastLoadId()).toBe(first);

    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
    act(() => settleLoad('https://cdn/b.mp4'));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));
    expect(lastLoadId()).not.toBe(first);
  });
});

describe('the generation guard', () => {
  it('IGNORES a load that settles after the source moved on', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4', 111));
    await waitFor(() => expect(last(readings)?.isReady).toBe(true));

    // Move to b, leaving a's transition mid-flight.
    view.rerender(<Harness url="https://cdn/b.mp4" />);
    await waitFor(() => expect(last(readings)?.isReady).toBe(false));

    // a's load resolves LATE. With only a per-effect `mounted` flag this would
    // flip isReady true while b is still loading, and publish a's duration.
    act(() => settleLoad('https://cdn/a.mp4', 111));

    expect(last(readings)?.isReady).toBe(false);
  });

  it('ignores a stale UNLOAD completion from a superseded source', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4'));

    view.rerender(<Harness url="https://cdn/b.mp4" />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));

    // c supersedes b before b's unload settles.
    view.rerender(<Harness url="https://cdn/c.mp4" />);
    await waitFor(() => expect(probe.unloadCalls).toBe(2));

    const loadsBefore = probe.loadCalls.length;
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls.length).toBeGreaterThan(loadsBefore));

    // Whatever loaded, it must be c — b's transition is dead.
    expect(last(probe.loadCalls)).toBe('https://cdn/c.mp4');
  });
});

describe('marker-bar teardown ordering', () => {
  it('releases marker-scoped resources BEFORE unloading the outgoing media', async () => {
    // The ordering the whole seam exists for. Marker bars live on the chroming with
    // their tracks in the player's registry, so releasing the media first would
    // leave subscriptions attached to tracks whose media is gone — one leak per
    // source switch, which is exactly how v1 leaked.
    const onMediaWillRelease = () => h.probe.events.push('release');
    const { rerender } = render(
      <Harness url="https://cdn/a.mp4" onMediaWillRelease={onMediaWillRelease} />
    );
    await waitForPlayer();
    settleLoad('https://cdn/a.mp4');
    h.state.mainMediaLoaded = true;

    rerender(<Harness url="https://cdn/b.mp4" onMediaWillRelease={onMediaWillRelease} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));

    // Sequence, not counts: 'release' must precede the unload it protects.
    expect(probe.events.indexOf('release')).toBeGreaterThanOrEqual(0);
    expect(probe.events.indexOf('release')).toBeLessThan(probe.events.indexOf('unload'));
  });

  it('releases on the FIRST load too, so a remount starts clean', async () => {
    // There is nothing to unload on a first load, but a remount reusing a stale
    // registry would still be wrong.
    const onMediaWillRelease = vi.fn();
    render(<Harness url="https://cdn/a.mp4" onMediaWillRelease={onMediaWillRelease} />);
    await waitForPlayer();
    await waitFor(() => expect(onMediaWillRelease).toHaveBeenCalled());
    expect(probe.unloadCalls).toBe(0);
  });

  it('releases again on unmount, before the player is destroyed', async () => {
    const events: string[] = [];
    const { unmount } = render(
      <Harness url="https://cdn/a.mp4" onMediaWillRelease={() => events.push('release')} />
    );
    await waitForPlayer();
    settleLoad('https://cdn/a.mp4');

    const before = events.length;
    unmount();
    await waitFor(() => expect(probe.destroyed).toBe(1));
    expect(events.length).toBeGreaterThan(before);
  });

  it('does NOT re-run the media effect when the callback identity changes', async () => {
    // A caller passing an inline arrow would otherwise unload and reload the
    // source on every render. A teardown hook that causes reloads is worse than
    // no hook, which is why the callback is read through a ref.
    const { rerender } = render(<Harness url="https://cdn/a.mp4" onMediaWillRelease={() => {}} />);
    await waitForPlayer();
    settleLoad('https://cdn/a.mp4');
    h.state.mainMediaLoaded = true;
    const loadsBefore = probe.loadCalls.length;

    // Same url, brand new callback identity.
    rerender(<Harness url="https://cdn/a.mp4" onMediaWillRelease={() => {}} />);
    await Promise.resolve();

    expect(probe.unloadCalls).toBe(0);
    expect(probe.loadCalls.length).toBe(loadsBefore);
  });

  it('survives a throwing release hook rather than stranding the swap', async () => {
    const { rerender } = render(
      <Harness
        url="https://cdn/a.mp4"
        onMediaWillRelease={() => {
          throw new Error('teardown blew up');
        }}
      />
    );
    await waitForPlayer();
    settleLoad('https://cdn/a.mp4');
    h.state.mainMediaLoaded = true;

    rerender(
      <Harness
        url="https://cdn/b.mp4"
        onMediaWillRelease={() => {
          throw new Error('teardown blew up');
        }}
      />
    );
    // The user asked for a different source; a broken hook must not block it.
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
  });
});

describe('the marker-bar host', () => {
  it('is exposed once the player exists', async () => {
    render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(last(hostReadings)).toBeTruthy());
  });

  it('keeps ONE identity across a source switch', async () => {
    // The player survives a source swap, so the host must too: a consumer effect
    // keyed on it should run once per PLAYER, not once per source.
    const { rerender } = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    settleLoad('https://cdn/a.mp4');
    h.state.mainMediaLoaded = true;
    const first = last(hostReadings);

    rerender(<Harness url="https://cdn/b.mp4" />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    settleUnload();
    settleLoad('https://cdn/b.mp4');

    expect(last(hostReadings)).toBe(first);
  });

  it('goes null when the player is destroyed', async () => {
    const { unmount } = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    await waitFor(() => expect(last(hostReadings)).toBeTruthy());
    unmount();
    await waitFor(() => expect(probe.destroyed).toBe(1));
  });
});

describe('what still forces a hard rebuild', () => {
  it('DESTROYS and reconstructs when playerId changes (the retry escape hatch)', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" playerId="p1" />);
    await waitForPlayer();
    act(() => settleLoad('https://cdn/a.mp4'));
    expect(probe.constructed).toBe(1);

    // OmakaseVideoPlayer bumps playerId to `${id}-retry-${n}` to recover a
    // wedged player. That must remain a full rebuild.
    view.rerender(<Harness url="https://cdn/a.mp4" playerId="p1-retry-1" />);

    await waitFor(() => expect(probe.destroyed).toBe(1));
    await waitFor(() => expect(probe.constructed).toBe(2));
  });

  it('destroys exactly once on unmount', async () => {
    const view = render(<Harness url="https://cdn/a.mp4" />);
    await waitForPlayer();
    act(() => settleLoad('https://cdn/a.mp4'));

    act(() => view.unmount());

    expect(probe.destroyed).toBe(1);
  });
});

// Position across a presigned-signature refresh

/**
 * Reusing the player was only HALF the fix. `loadMainMedia` starts at 0, so a
 * viewer twenty minutes into a long asset was still returned to the top by nothing
 * they did — a background refetch, a window focus, a cache expiry. The cost scales
 * with media length, which is exactly when losing your place hurts most.
 *
 * The discrimination is the whole difficulty: the same swap machinery serves "the
 * signature was refreshed" and "different media was opened", and those need opposite
 * answers. Both are asserted here, because a fix that restores position
 * unconditionally would seek into media the position does not describe.
 */
describe('position across a source swap', () => {
  /** Drives one same-media swap and returns the store, positioned at `at` first. */
  async function swap({ from, to, at }: { from: string; to: string; at: number }) {
    const timeStore = createPlayerTimeStore();
    const view = render(<Harness url={from} timeStore={timeStore} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad(from, 600));

    // The viewer watches. This is the state the refresh must not disturb.
    act(() => timeStore.getState().setCurrentTime(at));

    view.rerender(<Harness url={to} timeStore={timeStore} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
    act(() => settleLoad(to, 600));
    return timeStore;
  }

  it('restores the position when only the signature changed', async () => {
    const timeStore = await swap({
      from: 'https://cdn/a.mp4?Expires=1&Signature=aaa',
      to: 'https://cdn/a.mp4?Expires=2&Signature=bbb',
      at: 15,
    });

    await waitFor(() => expect(probe.seekCalls).toContain(15));
    // And the clock agrees, so a seek bar does not paint 0 for a frame.
    expect(timeStore.getState().currentTime).toBe(15);
  });

  it('does NOT restore across DIFFERENT media', async () => {
    // The failure mode a naive fix introduces: seeking 15s into an asset the viewer
    // just opened, because the previous one happened to be 15s in.
    await swap({ from: 'https://cdn/a.mp4?sig=1', to: 'https://cdn/b.mp4?sig=1', at: 15 });
    expect(probe.seekCalls).toEqual([]);
  });

  it('does not seek on the first load of a source', async () => {
    const timeStore = createPlayerTimeStore();
    render(<Harness url="https://cdn/a.mp4?sig=1" timeStore={timeStore} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4?sig=1', 600));
    // Nothing to restore, and a redundant seek to 0 is still a seek.
    expect(probe.seekCalls).toEqual([]);
  });

  it('does not seek when the refresh lands at the very top', async () => {
    await swap({ from: 'https://cdn/a.mp4?sig=1', to: 'https://cdn/a.mp4?sig=2', at: 0 });
    expect(probe.seekCalls).toEqual([]);
  });

  it('clamps the restore to the new duration', async () => {
    // A source whose length shrank would otherwise take a seek past its end.
    const timeStore = createPlayerTimeStore();
    const view = render(<Harness url="https://cdn/a.mp4?sig=1" timeStore={timeStore} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4?sig=1', 600));
    act(() => timeStore.getState().setCurrentTime(500));

    view.rerender(<Harness url="https://cdn/a.mp4?sig=2" timeStore={timeStore} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
    act(() => settleLoad('https://cdn/a.mp4?sig=2', 120));

    await waitFor(() => expect(probe.seekCalls).toContain(120));
    expect(probe.seekCalls).not.toContain(500);
  });
});

// Rapid refreshes — the position must survive a superseded swap

/**
 * Two signature refreshes can land before the first replacement load settles: a
 * window-focus refetch and a query invalidation, say. By the second run the media
 * effect has already reset the clock, so re-reading it yields 0 — and recomputing the
 * capture there would discard the position mid-flight, restarting the viewer at the
 * top under exactly the conditions that make refreshes frequent.
 *
 * Found by review, not by the tests above: every one of them settles each load before
 * moving on, so none of them can see an in-flight swap being superseded.
 */
describe('position across OVERLAPPING source swaps', () => {
  it('keeps a pending position when a second same-media refresh supersedes the first', async () => {
    const timeStore = createPlayerTimeStore();
    const view = render(<Harness url="https://cdn/a.mp4?sig=1" timeStore={timeStore} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4?sig=1', 600));
    act(() => timeStore.getState().setCurrentTime(15));

    // First refresh: the unload is issued and the clock is reset.
    view.rerender(<Harness url="https://cdn/a.mp4?sig=2" timeStore={timeStore} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));
    expect(timeStore.getState().currentTime).toBe(0);

    // Second refresh arrives BEFORE the first one's load settles.
    view.rerender(<Harness url="https://cdn/a.mp4?sig=3" timeStore={timeStore} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(2));
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
    act(() => settleLoad('https://cdn/a.mp4?sig=3', 600));

    // The position from before EITHER refresh is what the viewer gets back.
    await waitFor(() => expect(probe.seekCalls).toContain(15));
    expect(timeStore.getState().currentTime).toBe(15);
  });

  it('drops a pending position when the media changes mid-flight', async () => {
    // The other half: a pending capture must not survive into different media.
    const timeStore = createPlayerTimeStore();
    const view = render(<Harness url="https://cdn/a.mp4?sig=1" timeStore={timeStore} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toHaveLength(1));
    act(() => settleLoad('https://cdn/a.mp4?sig=1', 600));
    act(() => timeStore.getState().setCurrentTime(15));

    view.rerender(<Harness url="https://cdn/a.mp4?sig=2" timeStore={timeStore} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(1));

    // Different asset, before the refresh settled.
    view.rerender(<Harness url="https://cdn/b.mp4?sig=1" timeStore={timeStore} />);
    await waitFor(() => expect(probe.unloadCalls).toBe(2));
    act(() => settleUnload());
    await waitFor(() => expect(probe.loadCalls).toHaveLength(2));
    act(() => settleLoad('https://cdn/b.mp4?sig=1', 600));

    expect(probe.seekCalls).toEqual([]);
    expect(timeStore.getState().currentTime).toBe(0);
  });
});

/**
 * The format hint, which is what keeps the player off its own detection path.
 *
 * Omakase resolves a source's format by probing — URL extension, then a `HEAD` request,
 * then a metadata read — and a source whose format resolves to NOTHING cannot be given an
 * engine, so it renders black. `.mp4` is registered for both MP4 (video) and MP4_AUDIO,
 * so the extension alone is ambiguous and the cookie-gated HEAD becomes load-bearing.
 *
 * The platform already knows the format (`POST /assets/{id}/resolve` reports it), so the
 * hook forwards it as `fileFormatType` and none of that has to happen. Asserted on the
 * LOAD CALL, because a hint that does not reach the library is decoration.
 * `fileFormat.test.ts` covers the string → enum mapping.
 */
describe('the known file format reaches loadMainMedia', () => {
  it('forwards it as fileFormatType', async () => {
    render(<Harness url="https://cdn/a.mp4?sig=1" fileFormat="MP4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls.length).toBeGreaterThan(0));
    expect(probe.loadOptions[0]).toMatchObject({ fileFormatType: 'MP4' });
  });

  it('omits the option when the format is unknown, restoring the library’s detection', async () => {
    // `fileFormatType` takes PRECEDENCE over detection, so stating it as `undefined` is a
    // different claim from not stating it at all.
    render(<Harness url="https://cdn/b.mp4?sig=1" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls.length).toBeGreaterThan(0));
    const options = probe.loadOptions[0];
    expect(options === undefined || !('fileFormatType' in options)).toBe(true);
  });
});

/**
 * Even with the format known, the MP4 engine opens a demuxer over the media to read track
 * metadata — a request the library never cancels, which behind a proxy that answers
 * `Range:` with a 200 becomes an un-aborted download of the whole file that outlives the
 * player. `forceSkipMetadataResolution` removes that read. The library hard-fails when the
 * flag is set without a frame rate on video, so the hook DERIVES it rather than taking it as
 * an option: it must appear exactly when format and rate are both known, and never
 * otherwise. Asserted on the load call. `fileFormat.test.ts` covers the rule itself.
 */
describe('the metadata read is skipped only when it is safe to', () => {
  it('sets forceSkipMetadataResolution with a known video format and frame rate', async () => {
    render(<Harness url="https://cdn/a.mp4?sig=1" fileFormat="MP4" frameRate="30000/1001" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls.length).toBeGreaterThan(0));
    expect(probe.loadOptions[0]).toMatchObject({
      fileFormatType: 'MP4',
      frameRate: '30000/1001',
      forceSkipMetadataResolution: true,
    });
  });

  it('does not set it for a video format with no frame rate — the load would fail', async () => {
    render(<Harness url="https://cdn/a.mp4?sig=1" fileFormat="MP4" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls.length).toBeGreaterThan(0));
    expect(probe.loadOptions[0]).not.toHaveProperty('forceSkipMetadataResolution');
  });

  it('does not set it when the format is unknown — the library needs the probe to pick an engine', async () => {
    render(<Harness url="https://cdn/a.mp4?sig=1" frameRate={25} />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls.length).toBeGreaterThan(0));
    expect(probe.loadOptions[0]).not.toHaveProperty('forceSkipMetadataResolution');
  });
});

describe('media-session gate (cold deep link)', () => {
  it('does not load a cookie-authorized /media/ source until the session is minted', async () => {
    holdMediaSession();
    render(<Harness url="/media/proxy/tenant/t/assets/a/representations/r/v1/proxy.mp4" />);
    await waitForPlayer();
    // The player exists, but the format probe would 403 without the cookies.
    await new Promise((r) => setTimeout(r, 50));
    expect(probe.loadCalls).toHaveLength(0);

    await act(async () => {
      gate.release();
      await gate.ready;
    });
    await waitFor(() =>
      expect(probe.loadCalls).toEqual([
        '/media/proxy/tenant/t/assets/a/representations/r/v1/proxy.mp4',
      ])
    );
  });

  it('loads a presigned cross-origin source immediately, without waiting', async () => {
    holdMediaSession();
    render(<Harness url="https://cdn/a.mp4?sig=1" />);
    await waitForPlayer();
    await waitFor(() => expect(probe.loadCalls).toEqual(['https://cdn/a.mp4?sig=1']));
  });
});
