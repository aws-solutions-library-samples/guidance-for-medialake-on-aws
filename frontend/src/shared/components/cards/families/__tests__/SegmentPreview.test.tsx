/**
 * A moment's inline preview plays THAT moment: it starts at the in point and, on reaching
 * the out point, stops and returns to the in point instead of running on into the file.
 *
 * It is the shared card player (`CardVideoPlayer`): the moment is marked on the bar as a
 * search match, and nothing is laid over the player.
 */
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPlayerTimeStore } from '@/shared/player/playerTimeStore';

const seek = vi.fn();
const play = vi.fn();
const pause = vi.fn();
const store = { current: createPlayerTimeStore() };
/** React assigns this the div the player rendered. */
const container: { current: HTMLElement | null } = { current: null };
const options: { current: Record<string, unknown> | null } = { current: null };
const rangeBar = vi.fn();

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({ logger: { debug: vi.fn(), warn: vi.fn(), error: vi.fn() } }));
vi.mock('@/shared/player', () => ({
  useOmakasePlayer: (opts: Record<string, unknown>) => {
    options.current = opts;
    return {
      containerRef: container,
      isReady: true,
      error: null,
      state: { playing: false, duration: 30 },
      controls: { seek, play, pause, togglePlay: vi.fn() },
      timeStore: store.current,
      progressBarHost: null,
      tamsMediaStartTime: null,
      mediaLoadId: 1,
    };
  },
}));
vi.mock('@/shared/player/useLinkedRangeBar', () => ({
  useLinkedRangeBar: (opts: unknown) => rangeBar(opts),
}));

import { SegmentPreview } from '../SegmentPreview';

const preview = (props: { startMs?: number; endMs?: number }) =>
  render(
    <SegmentPreview
      playerId="p-1"
      src="https://example.invalid/proxy.mp4"
      label="moment"
      onPlayingChange={() => {}}
      onFailed={() => {}}
      {...props}
    />
  );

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
    get: () => ({ length: 1, start: () => 0, end: () => 30 }),
    configurable: true,
  });
  container.current?.appendChild(el);
  return state;
}

const tick = (seconds: number) => act(() => store.current.getState().setCurrentTime(seconds));

describe('SegmentPreview', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    store.current = createPlayerTimeStore();
    container.current = null;
    options.current = null;
    seek.mockClear();
    play.mockClear();
    pause.mockClear();
    rangeBar.mockClear();
  });
  afterEach(() => {
    vi.useRealTimers();
    cleanup();
  });

  it('starts at the in point, and plays once the cue has landed', () => {
    preview({ startMs: 7340, endMs: 10449 });
    expect(seek).toHaveBeenCalledWith(7.34);
    expect(play).not.toHaveBeenCalled();

    const media = attachMedia();
    act(() => void vi.advanceTimersByTime(300));
    expect(media.t).toBe(7.34);
    act(() => void vi.advanceTimersByTime(300));

    expect(play).toHaveBeenCalledTimes(1);
  });

  it('stops at the out point and returns to the in point', () => {
    preview({ startMs: 7340, endMs: 10449 });
    seek.mockClear();
    tick(9);
    tick(10.2);
    expect(pause).not.toHaveBeenCalled();
    tick(10.46);
    expect(pause).toHaveBeenCalledTimes(1);
    expect(seek).toHaveBeenCalledWith(7.34);
  });

  it('leaves a viewer who scrubbed past the moment where they put it', () => {
    preview({ startMs: 7340, endMs: 10449 });
    tick(20);
    tick(20.3);
    expect(pause).not.toHaveBeenCalled();
  });

  it('plays on when the moment has no out point', () => {
    preview({ startMs: 7340 });
    tick(9);
    tick(15);
    expect(pause).not.toHaveBeenCalled();
  });

  it('marks the moment on the bar as a search match', () => {
    preview({ startMs: 7340, endMs: 10449 });
    const last = rangeBar.mock.calls[rangeBar.mock.calls.length - 1]?.[0] as Record<
      string,
      unknown
    >;
    expect(last.span).toEqual({ startSeconds: 7.34, endSeconds: 10.449 });
    expect(last.label).toBe('PLAYER.SEARCH_MATCH');
    expect(last.offsetSeconds).toBe(0);
    expect(last.mediaLoadId).toBe(1);
  });

  it('uses the card player: stamp theme, unmuted, focus-scoped shortcuts', () => {
    preview({ startMs: 7340, endMs: 10449 });
    expect(options.current).toMatchObject({
      theme: 'stamp',
      initialMuted: false,
      autoPlay: false,
      keyboardShortcuts: 'focus',
    });
  });

  it('lays nothing over the player', () => {
    const { container: root } = preview({ startMs: 7340, endMs: 10449 });
    expect(root.querySelector('button')).toBeNull();
  });
});
