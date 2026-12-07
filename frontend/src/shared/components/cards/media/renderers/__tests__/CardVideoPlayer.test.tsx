/**
 * `CardVideoPlayer` — the one card video player.
 *
 * Pins what makes every card's bar the same as the asset search result card's: the
 * `stamp` theme (bar at the bottom of the card media), focus-scoped shortcuts as on the
 * embedded player, the range on that bar, and asset time mapped into player time for a
 * TAMS load.
 */
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPlayerTimeStore, type PlayerTimeStore } from '@/shared/player/playerTimeStore';
import type { SearchMatchSpan } from '@/shared/player/searchMatchBar';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { debug: vi.fn(), warn: vi.fn(), error: vi.fn() } }));

const seek = vi.fn();
const play = vi.fn();
const pause = vi.fn();
const controls = { seek, play, pause };
/** React assigns this the div the player rendered. */
const container: { current: HTMLElement | null } = { current: null };
const options: { current: Record<string, unknown> | null } = { current: null };
const rangeBar = vi.fn();
let player: {
  isReady: boolean;
  error: string | null;
  duration: number;
  tamsMediaStartTime: number | null;
  timeStore: PlayerTimeStore;
};

vi.mock('@/shared/player', () => ({
  useOmakasePlayer: (opts: Record<string, unknown>) => {
    options.current = opts;
    return {
      containerRef: container,
      isReady: player.isReady,
      error: player.error,
      state: { playing: false, duration: player.duration },
      controls,
      timeStore: player.timeStore,
      progressBarHost: null,
      tamsMediaStartTime: player.tamsMediaStartTime,
      mediaLoadId: 3,
    };
  },
}));
vi.mock('@/shared/player/useLinkedRangeBar', () => ({
  useLinkedRangeBar: (opts: unknown) => rangeBar(opts),
}));

import { CardVideoPlayer, type CardVideoPlayerProps } from '../CardVideoPlayer';

const lastRange = () =>
  rangeBar.mock.calls[rangeBar.mock.calls.length - 1]?.[0] as Record<string, unknown>;

function mount(props: Partial<CardVideoPlayerProps> = {}) {
  return render(
    <CardVideoPlayer
      playerId="card-1"
      url="https://example.invalid/proxy.mp4"
      poster={<img alt="poster" />}
      label="programme.mp4"
      onPlayingChange={() => {}}
      {...props}
    />
  );
}

/** A `<video>` in the rendered container whose playhead follows the cue's writes. */
function attachMedia() {
  const state = { t: 0 };
  const el = document.createElement('video');
  Object.defineProperty(el, 'currentTime', {
    get: () => state.t,
    set: (v: number) => {
      state.t = v;
    },
    configurable: true,
  });
  Object.defineProperty(el, 'paused', { get: () => true, configurable: true });
  Object.defineProperty(el, 'readyState', { get: () => 4, configurable: true });
  Object.defineProperty(el, 'seekable', {
    get: () => ({ length: 1, start: () => 0, end: () => 10_000 }),
    configurable: true,
  });
  container.current?.appendChild(el);
  return state;
}

const TAMS = { timerange: '[1000:0_4600:0)' };
const INTERVIEW: SearchMatchSpan = {
  startSeconds: 162,
  endSeconds: 351,
  parts: [
    { startSeconds: 162, endSeconds: 240 },
    { startSeconds: 300, endSeconds: 351 },
  ],
  kind: 'interview',
};

beforeEach(() => {
  vi.useFakeTimers();
  seek.mockClear();
  play.mockClear();
  pause.mockClear();
  rangeBar.mockClear();
  container.current = null;
  options.current = null;
  player = {
    isReady: true,
    error: null,
    duration: Number.NaN,
    tamsMediaStartTime: null,
    timeStore: createPlayerTimeStore(),
  };
});
afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

describe('CardVideoPlayer', () => {
  it('is the stamp chroming with the embedded player’s focus-scoped shortcuts', () => {
    mount();
    expect(options.current).toMatchObject({
      theme: 'stamp',
      keyboardShortcuts: 'focus',
      autoPlay: false,
      initialMuted: true,
    });
  });

  it('maps a TAMS card’s cue and range into player time', () => {
    player.tamsMediaStartTime = 994;
    player.duration = 3600;
    mount({ tams: TAMS, tamsOriginSeconds: 1000, cueSeconds: 162, range: INTERVIEW });

    expect(seek).toHaveBeenCalledWith(168);
    expect(lastRange()).toMatchObject({
      span: INTERVIEW,
      offsetSeconds: 6,
      enabled: true,
      mediaLoadId: 3,
    });
  });

  it('a range marker click seeks in player time', () => {
    player.tamsMediaStartTime = 994;
    mount({ tams: TAMS, tamsOriginSeconds: 1000, range: INTERVIEW });
    const onSeek = lastRange().onSeek as (seconds: number) => void;
    onSeek(300);
    expect(seek).toHaveBeenLastCalledWith(306);
  });

  it('waits for the media start before cueing or drawing the range of a TAMS load', () => {
    mount({ tams: TAMS, tamsOriginSeconds: 1000, cueSeconds: 162, range: INTERVIEW });
    expect(seek).not.toHaveBeenCalled();
    expect(lastRange().enabled).toBe(false);
  });

  it('skips the cue and the range of a TAMS load with no known origin', () => {
    player.tamsMediaStartTime = 994;
    const view = mount({ tams: TAMS, tamsOriginSeconds: null, cueSeconds: 162, range: INTERVIEW });
    expect(seek).not.toHaveBeenCalled();
    expect(lastRange().enabled).toBe(false);
    // Nothing to wait for, so the poster does not stay up.
    expect(view.queryByAltText('poster')).toBeNull();
  });

  it('uses offset 0 for a file and passes no TAMS-only options', () => {
    mount({ cueSeconds: 90, range: { startSeconds: 90, endSeconds: 120 }, frameRate: 25 });
    expect(seek).toHaveBeenCalledWith(90);
    expect(lastRange()).toMatchObject({ offsetSeconds: 0, enabled: true });
    expect(options.current).toMatchObject({ frameRate: 25, tams: undefined });
  });

  it('labels the range by its kind', () => {
    mount({ range: INTERVIEW });
    expect(lastRange().label).toBe('PLAYER.INTERVIEW_RANGE');
    cleanup();
    mount({ range: { startSeconds: 1, endSeconds: 2 }, rangeKind: 'search' });
    expect(lastRange().label).toBe('PLAYER.SEARCH_MATCH');
    cleanup();
    mount({ range: { startSeconds: 1, endSeconds: 2 } });
    expect(lastRange().label).toBe('PLAYER.SEGMENT_RANGE');
  });

  it('with playOnCue, plays once the cue has landed', () => {
    mount({ cueSeconds: 90, playOnCue: true });
    expect(play).not.toHaveBeenCalled();
    const media = attachMedia();
    act(() => void vi.advanceTimersByTime(300));
    expect(media.t).toBe(90);
    act(() => void vi.advanceTimersByTime(300));
    expect(play).toHaveBeenCalledTimes(1);
  });

  it('with playOnCue and no cue, plays as soon as it is ready', () => {
    mount({ playOnCue: true });
    expect(play).toHaveBeenCalledTimes(1);
  });

  it('with stopAtRangeEnd, pauses and returns to the start when playback crosses the end', () => {
    mount({ range: { startSeconds: 7, endSeconds: 10 }, stopAtRangeEnd: true });
    seek.mockClear();
    const tick = (s: number) => act(() => player.timeStore.getState().setCurrentTime(s));
    tick(9.8);
    expect(pause).not.toHaveBeenCalled();
    tick(10.1);
    expect(pause).toHaveBeenCalledTimes(1);
    expect(seek).toHaveBeenCalledWith(7);
  });

  it('does not stop a viewer who scrubbed past the end', () => {
    mount({ range: { startSeconds: 7, endSeconds: 10 }, stopAtRangeEnd: true });
    act(() => player.timeStore.getState().setCurrentTime(5));
    act(() => player.timeStore.getState().setCurrentTime(20));
    expect(pause).not.toHaveBeenCalled();
  });

  it('falls back to the poster and reports the failure on an error', () => {
    player.error = 'decode failed';
    const onFailed = vi.fn();
    const onPlayingChange = vi.fn();
    const view = mount({ onFailed, onPlayingChange });
    expect(view.getByAltText('poster')).toBeInTheDocument();
    expect(onFailed).toHaveBeenCalled();
    expect(onPlayingChange).toHaveBeenCalledWith(false);
  });

  it('shows the poster when the caller could not resolve a URL', () => {
    const view = mount({ resolveFailed: true });
    expect(view.getByAltText('poster')).toBeInTheDocument();
    expect(view.container.querySelector('#card-1')).toBeNull();
  });

  it('lays nothing over the player', () => {
    const view = mount({ range: INTERVIEW });
    expect(view.container.querySelector('button')).toBeNull();
    expect(view.container.querySelector('#card-1')).not.toBeNull();
  });
});
