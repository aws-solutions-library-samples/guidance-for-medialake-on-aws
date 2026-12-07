/**
 * `useDeepLinkSeek` — a deep link's start applied once per (asset, start, player instance),
 * verified against the media element and retried a bounded number of times.
 */
import { renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { PlayerControls } from '@/shared/player';
import { useDeepLinkSeek, type DeepLinkSeekReady } from '../useDeepLinkSeek';

const seek = vi.fn();
const controlsRef = { current: { seek } as unknown as PlayerControls };

interface Props {
  assetId: string;
  ready: DeepLinkSeekReady | null;
  startSeconds: number | undefined;
  mediaRoot?: { current: HTMLElement | null };
}

function setup(initial: Props) {
  return renderHook((props: Props) => useDeepLinkSeek({ ...props, controlsRef }), {
    initialProps: initial,
  });
}

/** A root holding a `<video>` whose playhead and paused state the test controls. */
function mediaRootWith(currentTime: number, paused = true) {
  const state = { t: currentTime, paused };
  const root = document.createElement('div');
  const video = document.createElement('video');
  Object.defineProperty(video, 'currentTime', { get: () => state.t, configurable: true });
  Object.defineProperty(video, 'paused', { get: () => state.paused, configurable: true });
  root.appendChild(video);
  return { ref: { current: root }, state };
}

beforeEach(() => {
  vi.useFakeTimers();
  seek.mockClear();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('useDeepLinkSeek', () => {
  it('does nothing before the player is ready', () => {
    setup({ assetId: 'a-1', ready: null, startSeconds: 162 });
    expect(seek).not.toHaveBeenCalled();
  });

  it('does nothing when the ready report is for another asset', () => {
    setup({ assetId: 'a-1', ready: { assetId: 'a-2', generation: 1 }, startSeconds: 162 });
    expect(seek).not.toHaveBeenCalled();
  });

  it('does nothing without a start', () => {
    setup({ assetId: 'a-1', ready: { assetId: 'a-1', generation: 1 }, startSeconds: undefined });
    expect(seek).not.toHaveBeenCalled();
  });

  it('seeks once per (asset, start, generation), not again on a re-render', () => {
    const ready = { assetId: 'a-1', generation: 1 };
    const { rerender } = setup({ assetId: 'a-1', ready, startSeconds: 162 });
    expect(seek).toHaveBeenCalledTimes(1);
    expect(seek).toHaveBeenCalledWith(162);

    rerender({ assetId: 'a-1', ready: { ...ready }, startSeconds: 162 });
    expect(seek).toHaveBeenCalledTimes(1);
  });

  it('seeks again for a new player instance (generation)', () => {
    const { rerender } = setup({
      assetId: 'a-1',
      ready: { assetId: 'a-1', generation: 1 },
      startSeconds: 162,
    });
    rerender({ assetId: 'a-1', ready: { assetId: 'a-1', generation: 2 }, startSeconds: 162 });
    expect(seek).toHaveBeenCalledTimes(2);
  });

  it('seeks again for a new start on the same asset', () => {
    const ready = { assetId: 'a-1', generation: 1 };
    const { rerender } = setup({ assetId: 'a-1', ready, startSeconds: 162 });
    rerender({ assetId: 'a-1', ready, startSeconds: 300 });
    expect(seek).toHaveBeenLastCalledWith(300);
    expect(seek).toHaveBeenCalledTimes(2);
  });

  it('retries every 300 ms while the element is stuck at 0, up to 6 calls in total', () => {
    const { ref } = mediaRootWith(0);
    setup({
      assetId: 'a-1',
      ready: { assetId: 'a-1', generation: 1 },
      startSeconds: 162,
      mediaRoot: ref,
    });
    expect(seek).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(300);
    expect(seek).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(300);
    expect(seek).toHaveBeenCalledTimes(3);
    vi.advanceTimersByTime(10_000);
    expect(seek).toHaveBeenCalledTimes(6);
  });

  it('stops once the element is past the start', () => {
    const { ref, state } = mediaRootWith(0);
    setup({
      assetId: 'a-1',
      ready: { assetId: 'a-1', generation: 1 },
      startSeconds: 162,
      mediaRoot: ref,
    });
    state.t = 162;
    vi.advanceTimersByTime(10_000);
    expect(seek).toHaveBeenCalledTimes(1);
  });

  it('stops once the element plays', () => {
    const { ref, state } = mediaRootWith(0);
    setup({
      assetId: 'a-1',
      ready: { assetId: 'a-1', generation: 1 },
      startSeconds: 162,
      mediaRoot: ref,
    });
    state.paused = false;
    vi.advanceTimersByTime(10_000);
    expect(seek).toHaveBeenCalledTimes(1);
  });

  it('does not retry without a media root', () => {
    setup({ assetId: 'a-1', ready: { assetId: 'a-1', generation: 1 }, startSeconds: 162 });
    vi.advanceTimersByTime(10_000);
    expect(seek).toHaveBeenCalledTimes(1);
  });

  it('does not retry a start under half a second', () => {
    const { ref } = mediaRootWith(0);
    setup({
      assetId: 'a-1',
      ready: { assetId: 'a-1', generation: 1 },
      startSeconds: 0.2,
      mediaRoot: ref,
    });
    vi.advanceTimersByTime(10_000);
    expect(seek).toHaveBeenCalledTimes(1);
  });

  it('clears its retry timer on unmount', () => {
    const { ref } = mediaRootWith(0);
    const { unmount } = setup({
      assetId: 'a-1',
      ready: { assetId: 'a-1', generation: 1 },
      startSeconds: 162,
      mediaRoot: ref,
    });
    unmount();
    vi.advanceTimersByTime(10_000);
    expect(seek).toHaveBeenCalledTimes(1);
  });
});
