/**
 * A `tams` load: Omakase gets `mainMediaType: TAMS` with only its own options, after the
 * viewer's token is in hand; every player carries the one page-wide authentication; and
 * a change of range reloads the same URL.
 */
import { useEffect } from 'react';
import { render, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const h = vi.hoisted(() => ({
  configs: [] as Record<string, unknown>[],
  loadOptions: [] as (Record<string, unknown> | undefined)[],
  instances: [] as unknown[],
  seeks: [] as number[],
  starts: [] as number[],
  loaded: false,
}));

vi.mock('@byomakase/omakase-player', () => {
  const settled = () => ({
    subscribe(handlers: { next?: (v: unknown) => void } = {}) {
      handlers.next?.(undefined);
      return { unsubscribe() {} };
    },
  });
  class FakePlayer {
    player = {
      onEvent$: { subscribe: () => ({ unsubscribe() {} }) },
      play: settled,
      pause: settled,
      seekTo: (t: number) => {
        h.seeks.push(t);
        return settled();
      },
      seekFromCurrentTime: settled,
      setPlaybackRate: settled,
      toggleFullScreen: settled,
      isFullScreen: () => false,
      getCurrentTime: () => 0,
      getDuration: () => 0,
      unloadMainMedia: settled,
      removeAllSidecarTracks: settled,
      get isMainMediaLoaded() {
        return h.loaded;
      },
      audio: {
        onEvent$: { subscribe: () => ({ unsubscribe() {} }) },
        volume: 1,
        muted: false,
        setVolume: settled,
        setMuted: settled,
        toggleMuted: settled,
      },
    };
    chroming = {
      setThemeConfig: settled,
      setWatermark: settled,
      setFloatingTimeVisible: settled,
      setThumbnailTrack: settled,
    };
    constructor(config: Record<string, unknown>) {
      h.configs.push(config);
      h.instances.push(this);
    }
    loadMainMedia(_url: string, options?: Record<string, unknown>) {
      h.loadOptions.push(options);
      const start = h.starts.shift() ?? 1761200003;
      h.loaded = true;
      return {
        subscribe(handlers: { next?: (v: unknown) => void } = {}) {
          handlers.next?.({ duration: 3600, tamsMetadata: { mediaStartTime: start } });
          return { unsubscribe() {} };
        },
      };
    }
    destroy() {}
  }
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
vi.mock('@/shared/api/mediaSession', () => ({
  isSignedMediaSrc: () => false,
  whenMediaSessionReady: () => Promise.resolve(),
}));
const prime = vi.fn(() => Promise.resolve());
vi.mock('../apiAuthentication', () => ({
  apiAuthentication: { authentication: { type: 'custom', headers: () => ({ headers: {} }) } },
  primeApiToken: () => prime(),
}));

const { useOmakasePlayer } = await import('../useOmakasePlayer');
const { createPlayerTimeStore } = await import('../playerTimeStore');
const { apiAuthentication } = await import('../apiAuthentication');

const URL_ = 'https://app.test/v1/media/tams/a-1/sources/s-1';
const seen = { start: null as number | null };
const onStart = (value: number | null) => {
  seen.start = value;
};

function Harness({
  tams,
  timeStore,
}: {
  tams?: { timerange?: string; duration?: number };
  timeStore?: ReturnType<typeof createPlayerTimeStore>;
}) {
  const { containerRef, tamsMediaStartTime } = useOmakasePlayer({
    url: URL_,
    timeStore,
    playerId: 'live-1',
    theme: 'default',
    // A file hint a TAMS load must not pass on.
    fileFormat: 'HLS',
    frameRate: 25,
    tams,
  });
  useEffect(() => onStart(tamsMediaStartTime), [tamsMediaStartTime]);
  return <div id="live-1" ref={containerRef} />;
}

beforeEach(() => {
  h.configs.length = 0;
  h.loadOptions.length = 0;
  h.instances.length = 0;
  prime.mockClear();
  seen.start = null;
  h.seeks.length = 0;
  h.starts.length = 0;
  h.loaded = false;
});

describe('tams load', () => {
  it('loads as TAMS with only its own options, after priming the token', async () => {
    render(<Harness tams={{ timerange: '[1761200000:0_1761203600:0)' }} />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    expect(prime).toHaveBeenCalledTimes(1);
    expect(h.loadOptions[0]).toEqual({
      mainMediaType: 'TAMS',
      timerange: '[1761200000:0_1761203600:0)',
    });
    await waitFor(() => expect(seen.start).toBe(1761200003));
  });

  it('a sliding window is a duration', async () => {
    render(<Harness tams={{ duration: 3600 }} />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    expect(h.loadOptions[0]).toEqual({ mainMediaType: 'TAMS', duration: 3600 });
  });

  it('every player carries the one page-wide authentication', async () => {
    render(<Harness />);
    await waitFor(() => expect(h.configs).toHaveLength(1));
    expect(h.configs[0]!.authentication).toBe(apiAuthentication.authentication);
    expect(h.configs[0]).not.toHaveProperty('playerControllerConfig');
    // Not TAMS: no priming, the file hints pass through.
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    expect(prime).not.toHaveBeenCalled();
    expect(h.loadOptions[0]).toMatchObject({ fileFormatType: 'HLS', frameRate: 25 });
  });

  it('a new range reloads the same URL', async () => {
    const { rerender } = render(<Harness tams={{ timerange: '[1761200000:0_' }} />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    rerender(<Harness tams={{ timerange: '[1761200000:0_1761203600:0)' }} />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(2));
    expect(h.loadOptions[1]).toMatchObject({ timerange: '[1761200000:0_1761203600:0)' });
  });

  it('a new range keeps the viewer at the same flow time, not the same media time', async () => {
    // Live window loaded from flow 1761200003; the viewer is 100 s in, at flow 1761200103.
    // The on-demand reload begins at flow 1761200050: the same picture is at 53 s.
    h.starts.push(1761200003, 1761200050);
    const timeStore = createPlayerTimeStore();
    const { rerender } = render(<Harness tams={{ duration: 3600 }} timeStore={timeStore} />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    await waitFor(() => expect(seen.start).toBe(1761200003));
    timeStore.getState().setCurrentTime(100);
    rerender(<Harness tams={{ timerange: '[1761200050:0_1761203650:0)' }} timeStore={timeStore} />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(2));
    await waitFor(() => expect(h.seeks).toEqual([53]));
  });

  it('a position the new range does not reach back to is dropped', async () => {
    h.starts.push(1761200003, 1761200500);
    const timeStore = createPlayerTimeStore();
    const { rerender } = render(<Harness tams={{ duration: 3600 }} timeStore={timeStore} />);
    await waitFor(() => expect(seen.start).toBe(1761200003));
    timeStore.getState().setCurrentTime(100);
    rerender(<Harness tams={{ timerange: '[1761200500:0_1761204100:0)' }} timeStore={timeStore} />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(2));
    await waitFor(() => expect(seen.start).toBe(1761200500));
    expect(h.seeks).toEqual([]);
  });
});
