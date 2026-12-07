/**
 * `AssetCardData.cueSeconds` — the inline video player is CUED to a moment inside the
 * file: a seek, never a play.
 *
 * Why the cue writes the ELEMENT and not only the player control: measured on a deployed
 * interview page, `controls.seek` alone left `currentTime` at 0 while the chroming had
 * rendered and the element reported `readyState 4` / `duration 1158` — and assigning
 * `video.currentTime` moved it immediately and held. `controls.seek` is a silent no-op
 * while the hook's player ref is empty and `run()` swallows the observable error, so a
 * dropped seek is indistinguishable from a successful one, and the time store cannot
 * adjudicate because `controls.seek` writes it optimistically. The `<video>` in our own
 * container is therefore both the mechanism and the only honest read of whether it took.
 */

import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, cleanup, act } from '@testing-library/react';
import { VideoRenderer } from '../VideoRenderer';
import type { AssetCardData } from '../../../types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { debug: vi.fn(), warn: vi.fn(), error: vi.fn() } }));

const seek = vi.fn();
const play = vi.fn();
/** React owns this ref and assigns it the div the component rendered. */
const container: { current: HTMLElement | null } = { current: null };
let playerState: { isReady: boolean; duration: number; tamsMediaStartTime: number | null } = {
  isReady: true,
  duration: Number.NaN,
  tamsMediaStartTime: null,
};
const rangeBar = vi.fn();

vi.mock('@/shared/player', () => ({
  useOmakasePlayer: () => ({
    containerRef: container,
    isReady: playerState.isReady,
    error: null,
    state: { playing: false, duration: playerState.duration },
    controls: { seek, play, pause: vi.fn() },
    timeStore: { subscribe: () => () => {}, getState: () => ({ currentTime: 0 }) },
    progressBarHost: null,
    tamsMediaStartTime: playerState.tamsMediaStartTime,
    mediaLoadId: 1,
  }),
  preloadOmakasePlayer: vi.fn(),
}));
vi.mock('@/shared/player/useLinkedRangeBar', () => ({
  useLinkedRangeBar: (opts: unknown) => rangeBar(opts),
}));

vi.mock('../../useCardPlayerSlot', () => ({
  useCardPlayerSlot: () => ({
    wrapperRef: { current: null },
    shouldMountPlayer: true,
    slotProps: { onPointerEnter: vi.fn(), onFocus: vi.fn(), onPointerDown: vi.fn() },
    setPlaying: vi.fn(),
  }),
}));

const FILE_PLAYBACK = {
  url: 'https://example.invalid/proxy.mp4',
  format: 'mp4',
  representationId: 'rep-1',
};
let playback: Record<string, unknown> = FILE_PLAYBACK;

vi.mock('@/features/asset-detail/api/playback', () => ({
  // `useAssetPlayback`, not `useAssetPlaybackUrl`: the renderer now takes the whole
  // resolution so it can hand the player the `format` the platform recorded, instead of
  // leaving the library to probe for it. Same cache entry, so this is not an extra read.
  useAssetPlayback: () => ({ data: playback, isError: false }),
}));

const video: AssetCardData = {
  id: 'a-1',
  filename: 'programme.mp4',
  fileType: 'Video',
  dateCreated: '',
  dateModified: '',
  type: 'video',
  thumbnail: '/media/thumb/a-1.webp',
};

/**
 * Attach a `<video>` to the container the component actually rendered, reporting a mutable
 * `currentTime` / `paused`.
 *
 * Called AFTER render on purpose: React owns `containerRef` and assigns it the div it
 * rendered, so a host prepared beforehand is discarded. That ordering is also what happens
 * for real — the player's media element appears once the library has initialised, which is
 * exactly why the opening cue attempt can find nothing and why the retry exists.
 *
 * Getter-backed so a test can move the playhead mid-run without fighting
 * `HTMLMediaElement`'s own accessors.
 */
function attachMedia(currentTime: number, paused = true, readyState = 4) {
  const state = { t: currentTime, paused };
  const el = document.createElement('video');
  // Writable on purpose: the cue's mechanism IS assigning `currentTime`, so a getter-only
  // stub would make the thing under test unobservable (and throw on assignment).
  Object.defineProperty(el, 'currentTime', {
    get: () => state.t,
    set: (v: number) => {
      state.t = v;
    },
    configurable: true,
  });
  Object.defineProperty(el, 'paused', { get: () => state.paused, configurable: true });
  Object.defineProperty(el, 'readyState', { get: () => readyState, configurable: true });
  Object.defineProperty(el, 'seekable', {
    get: () => ({ length: 1, start: () => 0, end: () => 10_000 }),
    configurable: true,
  });
  if (!container.current) throw new Error('the component rendered no container');
  container.current.appendChild(el);
  return state;
}

beforeEach(() => {
  vi.useFakeTimers();
  seek.mockClear();
  play.mockClear();
  container.current = null;
  playerState = { isReady: true, duration: Number.NaN, tamsMediaStartTime: null };
  playback = FILE_PLAYBACK;
  rangeBar.mockClear();
});
afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

describe('cueSeconds on the video renderer', () => {
  it('seeks to the cue once the player is ready, and never plays', () => {
    render(
      <VideoRenderer data={{ ...video, cueSeconds: 1832.5 }} size="medium" thumbnailScale="fill" />
    );

    expect(seek).toHaveBeenCalledWith(1832.5);
    expect(play).not.toHaveBeenCalled();
  });

  it('MOVES THE ELEMENT once it has metadata — the control alone does not', () => {
    render(
      <VideoRenderer data={{ ...video, cueSeconds: 90 }} size="medium" thumbnailScale="fill" />
    );
    // The opening attempt finds no element yet (the player mounts its media async), so the
    // element write lands on the retry — which is exactly why the retry exists.
    const media = attachMedia(0);
    expect(media.t).toBe(0);

    act(() => void vi.advanceTimersByTime(300));

    expect(media.t).toBe(90);
    expect(seek).toHaveBeenCalledWith(90);
  });

  it('RETRIES while the element is still sitting at the very start', () => {
    render(
      <VideoRenderer data={{ ...video, cueSeconds: 90 }} size="medium" thumbnailScale="fill" />
    );
    // readyState 0: no metadata, so the element cannot be written and the cue keeps asking.
    attachMedia(0, true, 0);

    expect(seek).toHaveBeenCalledTimes(1);
    act(() => void vi.advanceTimersByTime(300));
    expect(seek).toHaveBeenCalledTimes(2);
    act(() => void vi.advanceTimersByTime(300));
    expect(seek).toHaveBeenCalledTimes(3);
  });

  it('is BOUNDED — it gives up rather than seeking forever', () => {
    render(
      <VideoRenderer data={{ ...video, cueSeconds: 90 }} size="medium" thumbnailScale="fill" />
    );
    attachMedia(0, true, 0); // never gains metadata, so the cue can never land

    act(() => void vi.advanceTimersByTime(10_000));

    expect(seek).toHaveBeenCalledTimes(6);
  });

  it('stops as soon as the element reports the cue landed', () => {
    render(
      <VideoRenderer data={{ ...video, cueSeconds: 90 }} size="medium" thumbnailScale="fill" />
    );
    const media = attachMedia(0, true, 0);
    const opening = seek.mock.calls.length;

    media.t = 90; // something else moved it there
    act(() => void vi.advanceTimersByTime(1200));

    expect(seek).toHaveBeenCalledTimes(opening);
  });

  it('never fights a viewer who has started playback', () => {
    render(
      <VideoRenderer data={{ ...video, cueSeconds: 90 }} size="medium" thumbnailScale="fill" />
    );
    const opening = seek.mock.calls.length;

    // Playing, and away from the in point: whoever moved it, the cue must stand down.
    attachMedia(12, false);
    act(() => void vi.advanceTimersByTime(3000));

    expect(seek).toHaveBeenCalledTimes(opening);
  });

  it('HOLDS the poster until the playhead is actually at the cue', () => {
    /*
      Revealing the player on `isReady` showed the file's opening frame — or black, before
      the first frame decodes — and then jumped to the cue. The reader saw the wrong picture
      flash over a correct one, which is the "it refreshes and goes black" report.
    */
    const { container } = render(
      <VideoRenderer data={{ ...video, cueSeconds: 90 }} size="medium" thumbnailScale="fill" />
    );
    const poster = () => container.querySelector('[data-testid=card-thumbnail], img');

    const media = attachMedia(0);
    expect(poster()).not.toBeNull(); // still at the top of the file: keep the still up

    media.t = 90;
    act(() => void vi.advanceTimersByTime(600));

    expect(poster()).toBeNull(); // the playhead is where the still was, so reveal it
  });

  it('reveals an UNCUED player immediately — there is nothing to wait for', () => {
    const { container } = render(
      <VideoRenderer data={video} size="medium" thumbnailScale="fill" />
    );

    expect(container.querySelector('[data-testid=card-thumbnail], img')).toBeNull();
  });

  it('clamps a cue past the end to just inside the duration', () => {
    playerState = { isReady: true, duration: 100, tamsMediaStartTime: null };

    render(
      <VideoRenderer data={{ ...video, cueSeconds: 500 }} size="medium" thumbnailScale="fill" />
    );

    expect(seek).toHaveBeenCalledWith(99.9);
  });

  it('does nothing without a cue, with a non-positive one, or before ready', () => {
    render(<VideoRenderer data={video} size="medium" thumbnailScale="fill" />);
    render(
      <VideoRenderer
        data={{ ...video, id: 'a-2', cueSeconds: 0 }}
        size="medium"
        thumbnailScale="fill"
      />
    );
    playerState = { isReady: false, duration: Number.NaN, tamsMediaStartTime: null };
    render(
      <VideoRenderer
        data={{ ...video, id: 'a-3', cueSeconds: 12 }}
        size="medium"
        thumbnailScale="fill"
      />
    );

    expect(seek).not.toHaveBeenCalled();
  });

  it('CUES A LIVE-SOURCE HOUR in player time, once the load reports its media start', () => {
    /*
      A live-source asset plays as TAMS, whose time 0 is the load's first segment, not the
      asset's start. The cue used to be dropped for it, so an interview card opened at the
      top of the hour; it is now placed at cue + (origin − media start).
    */
    playback = {
      url: 'https://example.invalid/media/tams/a-1/sources/s-1',
      source: {
        kind: 'tams',
        live: false,
        url: 'https://example.invalid/media/tams/a-1/sources/s-1',
        load: { timerange: '[1000:0_4600:0)' },
        originSeconds: 1000,
      },
    };
    playerState = { isReady: true, duration: 3600, tamsMediaStartTime: 994 };

    render(
      <VideoRenderer
        data={{ ...video, cueSeconds: 162, cueEndSeconds: 351 }}
        size="medium"
        thumbnailScale="fill"
      />
    );

    expect(seek).toHaveBeenCalledWith(168);
    const last = rangeBar.mock.calls[rangeBar.mock.calls.length - 1]?.[0] as Record<
      string,
      unknown
    >;
    expect(last.offsetSeconds).toBe(6);
    expect(last.span).toEqual({ startSeconds: 162, endSeconds: 351 });
    expect(last.label).toBe('PLAYER.SEGMENT_RANGE');
    expect(last.enabled).toBe(true);
  });

  it('WAITS for the media start before cueing a live-source hour', () => {
    playback = {
      url: 'https://example.invalid/media/tams/a-1/sources/s-1',
      source: {
        kind: 'tams',
        live: false,
        url: 'https://example.invalid/media/tams/a-1/sources/s-1',
        load: { timerange: '[1000:0_4600:0)' },
        originSeconds: 1000,
      },
    };
    playerState = { isReady: true, duration: 3600, tamsMediaStartTime: null };

    render(
      <VideoRenderer
        data={{ ...video, cueSeconds: 162, cueEndSeconds: 351 }}
        size="medium"
        thumbnailScale="fill"
      />
    );

    expect(seek).not.toHaveBeenCalled();
    const last = rangeBar.mock.calls[rangeBar.mock.calls.length - 1]?.[0] as Record<
      string,
      unknown
    >;
    expect(last.enabled).toBe(false);
  });

  it('marks an interview card with its parts, labelled as an interview', () => {
    render(
      <VideoRenderer
        data={{
          ...video,
          cueSeconds: 162,
          cueEndSeconds: 351,
          cueParts: [
            { startSeconds: 162, endSeconds: 240 },
            { startSeconds: 300, endSeconds: 351 },
          ],
        }}
        size="medium"
        thumbnailScale="fill"
      />
    );

    const last = rangeBar.mock.calls[rangeBar.mock.calls.length - 1]?.[0] as Record<
      string,
      unknown
    >;
    expect(last.label).toBe('PLAYER.INTERVIEW_RANGE');
    expect(last.span).toMatchObject({ kind: 'interview', startSeconds: 162, endSeconds: 351 });
    expect(last.offsetSeconds).toBe(0);
  });
});
