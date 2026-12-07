/**
 * playerTeardown — hard-release semantics.
 *
 * The critical property: teardown must fully release the media pipeline and
 * clear injected DOM even when the library's own `destroy()` throws
 * mid-chain (the real-world "Audio not set up" case), because the library's
 * destroy is a comma-chained expression that abandons all remaining steps on
 * the first throw.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { hardDestroyPlayer, type DestroyablePlayer } from '../playerTeardown';

/** Container with library-style injected children (media element + chrome). */
function makeContainer(): { container: HTMLElement; video: HTMLVideoElement } {
  const container = document.createElement('div');
  const video = document.createElement('video');
  video.setAttribute('src', 'blob:media-pipeline');
  const chrome = document.createElement('div');
  chrome.className = 'omakase-player';
  container.append(video, chrome);
  document.body.appendChild(container);
  return { container, video };
}

beforeEach(() => {
  document.body.innerHTML = '';
});

describe('hardDestroyPlayer', () => {
  it('releases the media element, destroys the player, and clears injected DOM', () => {
    const { container, video } = makeContainer();
    const pause = vi.spyOn(video, 'pause').mockImplementation(() => {});
    const load = vi.spyOn(video, 'load').mockImplementation(() => {});
    const player: DestroyablePlayer = { destroy: vi.fn() };

    hardDestroyPlayer(player, container);

    expect(pause).toHaveBeenCalled();
    expect(video.getAttribute('src')).toBeNull();
    expect(load).toHaveBeenCalled();
    expect(player.destroy).toHaveBeenCalled();
    expect(container.childNodes.length).toBe(0);
  });

  it('still releases media and clears DOM when destroy() throws mid-chain', () => {
    const { container, video } = makeContainer();
    const pause = vi.spyOn(video, 'pause').mockImplementation(() => {});
    const load = vi.spyOn(video, 'load').mockImplementation(() => {});
    const player: DestroyablePlayer = {
      destroy: vi.fn(() => {
        throw new Error('Audio not set up');
      }),
    };

    expect(() => hardDestroyPlayer(player, container)).not.toThrow();
    // The media pipeline is released BEFORE destroy(), so a throw cannot leave
    // HLS buffering in the background.
    expect(pause).toHaveBeenCalled();
    expect(video.getAttribute('src')).toBeNull();
    expect(load).toHaveBeenCalled();
    // And leftover chroming DOM is cleared even though the library aborted.
    expect(container.childNodes.length).toBe(0);
  });

  it('handles multiple media elements under one container', () => {
    const container = document.createElement('div');
    const a = document.createElement('video');
    const b = document.createElement('audio');
    a.setAttribute('src', 'blob:a');
    b.setAttribute('src', 'blob:b');
    container.append(a, b);
    document.body.appendChild(container);
    vi.spyOn(a, 'pause').mockImplementation(() => {});
    vi.spyOn(b, 'pause').mockImplementation(() => {});
    vi.spyOn(a, 'load').mockImplementation(() => {});
    vi.spyOn(b, 'load').mockImplementation(() => {});

    hardDestroyPlayer({ destroy: vi.fn() }, container);

    expect(a.getAttribute('src')).toBeNull();
    expect(b.getAttribute('src')).toBeNull();
  });

  it('tolerates a null player, a detached container, and a null container', () => {
    const detached = document.createElement('div');
    const video = document.createElement('video');
    vi.spyOn(video, 'pause').mockImplementation(() => {});
    vi.spyOn(video, 'load').mockImplementation(() => {});
    detached.appendChild(video);

    expect(() => hardDestroyPlayer(null, detached)).not.toThrow();
    expect(() => hardDestroyPlayer(null, null)).not.toThrow();
    expect(() => hardDestroyPlayer({ destroy: vi.fn() }, null)).not.toThrow();
  });

  it('reattaches a detached container for the duration of destroy() so the library can resolve its elements by id', () => {
    // React removes the container before the hook's cleanup when a renderer's
    // error branch drops the player div while the player is still alive. Omakase's
    // destroy() resolves its video by document.getElementById and throws on a
    // detached tree, abandoning every later teardown step (document listeners,
    // media-chrome state receivers).
    const container = document.createElement('div');
    const video = document.createElement('video');
    video.id = 'video-abc';
    vi.spyOn(video, 'pause').mockImplementation(() => {});
    vi.spyOn(video, 'load').mockImplementation(() => {});
    container.appendChild(video);
    expect(container.isConnected).toBe(false);

    let seenById: Element | null = null;
    let connectedDuringDestroy = false;
    const player: DestroyablePlayer = {
      destroy: () => {
        connectedDuringDestroy = container.isConnected;
        seenById = document.getElementById('video-abc');
      },
    };
    hardDestroyPlayer(player, container);
    expect(connectedDuringDestroy).toBe(true);
    expect(seenById).toBe(video);
    // And it does not stay in the document afterwards.
    expect(container.isConnected).toBe(false);
    expect(document.body.childElementCount).toBe(0);
  });

  it('cancels remote-playback availability watchers so the browser can collect the media element', () => {
    const { container, video } = makeContainer();
    vi.spyOn(video, 'pause').mockImplementation(() => {});
    vi.spyOn(video, 'load').mockImplementation(() => {});
    const cancel = vi.fn(() => Promise.resolve());
    Object.defineProperty(video, 'remote', {
      value: { cancelWatchAvailability: cancel },
      configurable: true,
    });

    hardDestroyPlayer({ destroy: vi.fn() }, container);
    expect(cancel).toHaveBeenCalledTimes(1);
  });
});
