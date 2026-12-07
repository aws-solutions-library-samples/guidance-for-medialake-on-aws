/**
 * `poster` — a still shown over the video until it first plays.
 *
 * Two jobs, and both matter for a card or detail page opening on a real picture instead of black:
 *   1. it is handed to `loadMainMedia` as the library's `poster` load option;
 *   2. when the frame arrives AFTER the load began (its lookup runs in parallel with the media
 *      resolving) it is written onto the live `<video>` — but only while nothing has played, so a
 *      late stale picture can never cover a frame the viewer already moved to.
 */
import { act, render, waitFor } from '@testing-library/react';
import { useEffect } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const h = vi.hoisted(() => ({
  loadOptions: [] as (Record<string, unknown> | undefined)[],
  built: 0,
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
      seekTo: settled,
      seekFromCurrentTime: settled,
      setPlaybackRate: settled,
      toggleFullScreen: settled,
      isFullScreen: () => false,
      getCurrentTime: () => 0,
      getDuration: () => 0,
      unloadMainMedia: settled,
      removeAllSidecarTracks: settled,
      isMainMediaLoaded: false,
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
    constructor() {
      h.built += 1;
    }
    loadMainMedia(_url: string, options?: Record<string, unknown>) {
      h.loadOptions.push(options);
      return { subscribe: () => ({ unsubscribe() {} }) };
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
  isSignedMediaSrc: (src: string) => src.startsWith('/media/'),
  whenMediaSessionReady: () => Promise.resolve(),
}));

const { useOmakasePlayer } = await import('../useOmakasePlayer');

function Harness({ poster }: { poster?: string }) {
  const { containerRef } = useOmakasePlayer({
    url: 'https://cdn/a.mp4',
    playerId: 'p1',
    theme: 'default',
    poster,
  });
  // The real library renders its <video> into the container; stand one in.
  useEffect(() => {
    const el = containerRef.current;
    if (el && !el.querySelector('video')) el.appendChild(document.createElement('video'));
  });
  return <div id="p1" ref={containerRef} />;
}

const videoOf = (container: HTMLElement) => container.querySelector('video') as HTMLVideoElement;

beforeEach(() => {
  h.loadOptions.length = 0;
  h.built = 0;
});

describe('the load option', () => {
  it('hands the poster to loadMainMedia', async () => {
    render(<Harness poster="https://cdn/f_.0000003.jpg" />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    expect(h.loadOptions[0]).toMatchObject({ poster: 'https://cdn/f_.0000003.jpg' });
  });

  it('sends no poster key at all when there is none', async () => {
    render(<Harness />);
    await waitFor(() => expect(h.built).toBeGreaterThan(0));
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    expect(h.loadOptions[0] === undefined || !('poster' in h.loadOptions[0])).toBe(true);
  });
});

describe('a poster that arrives after the load began', () => {
  it('is written onto the live video while nothing has played', async () => {
    const view = render(<Harness />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    const video = videoOf(view.container);
    expect(video.getAttribute('poster')).toBeNull();

    view.rerender(<Harness poster="https://cdn/f_.0000003.jpg" />);

    await waitFor(() => expect(video.getAttribute('poster')).toBe('https://cdn/f_.0000003.jpg'));
  });

  it('does not touch a video that has already moved off the start', async () => {
    const view = render(<Harness />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    const video = videoOf(view.container);
    Object.defineProperty(video, 'currentTime', { value: 12, configurable: true });

    view.rerender(<Harness poster="https://cdn/f_.0000003.jpg" />);
    await act(async () => {});

    expect(video.getAttribute('poster')).toBeNull();
  });

  it('does not touch a video that is playing', async () => {
    const view = render(<Harness />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    const video = videoOf(view.container);
    Object.defineProperty(video, 'paused', { value: false, configurable: true });

    view.rerender(<Harness poster="https://cdn/f_.0000003.jpg" />);
    await act(async () => {});

    expect(video.getAttribute('poster')).toBeNull();
  });

  it('follows a poster that changes while still unplayed', async () => {
    const view = render(<Harness poster="https://cdn/thumb.webp" />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    const video = videoOf(view.container);

    view.rerender(<Harness poster="https://cdn/f_.0000003.jpg" />);

    await waitFor(() => expect(video.getAttribute('poster')).toBe('https://cdn/f_.0000003.jpg'));
    // The player itself is not rebuilt for a new still.
    expect(h.built).toBe(1);
    expect(h.loadOptions).toHaveLength(1);
  });

  it('clears the poster when the new source has none', async () => {
    const view = render(<Harness poster="https://cdn/f_.0000003.jpg" />);
    await waitFor(() => expect(h.loadOptions).toHaveLength(1));
    const video = videoOf(view.container);
    video.setAttribute('poster', 'https://cdn/f_.0000003.jpg');

    view.rerender(<Harness />);

    await waitFor(() => expect(video.getAttribute('poster')).toBeNull());
  });
});
