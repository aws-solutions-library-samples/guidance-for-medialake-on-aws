/**
 * Hard-release for Omakase player instances.
 *
 * The library's `destroy()` methods are comma-chained expressions with no internal
 * try/catch (29 such bodies in the 1.1.0 bundle), so one throw skips every later
 * step and leaves HLS buffering. This releases the media element itself first, so
 * that does not depend on the library succeeding.
 */

import { logger } from '@/utils/logger';

/** Minimal player surface this module needs. */
export interface DestroyablePlayer {
  destroy: () => void;
}

/** Order matters: media element, then library, then leftover DOM. */
export function hardDestroyPlayer(
  player: DestroyablePlayer | null,
  containerEl: HTMLElement | null
): void {
  // Independent of library state, so a failed destroy() still drops the decoder.
  try {
    containerEl?.querySelectorAll<HTMLMediaElement>('video, audio').forEach((mediaEl) => {
      mediaEl.pause();
      mediaEl.removeAttribute('src');
      mediaEl.load();
      // media-chrome watches remote-playback (cast/AirPlay) availability on the
      // media element. An active watcher is a browser "pending activity" that keeps
      // a detached <video> — and everything it references — alive after teardown.
      cancelRemotePlaybackWatch(mediaEl);
    });
  } catch {
    /* best-effort — container may already be detached */
  }

  if (player) {
    // The library resolves its own elements with document.getElementById while
    // destroying, so it throws — and abandons every later step (document listeners,
    // media-chrome state receivers) — when the container has already left the
    // document. React removes it first whenever a renderer's error branch drops the
    // player div while the player is alive. Reattach, hidden, for the call.
    const holder = reattachForTeardown(containerEl);
    try {
      player.destroy();
    } catch (e) {
      logger.warn(
        '[playerTeardown] player.destroy() threw mid-teardown (library chain aborted); media pipeline released and DOM cleared manually',
        { error: e instanceof Error ? e.message : String(e) }
      );
    } finally {
      holder?.remove();
    }
  }

  // Containers hold no React children, so this only removes library-injected nodes.
  try {
    if (containerEl && containerEl.isConnected) {
      containerEl.replaceChildren();
    }
  } catch {
    /* container already gone */
  }
}

function cancelRemotePlaybackWatch(mediaEl: HTMLMediaElement): void {
  const remote = (
    mediaEl as HTMLMediaElement & { remote?: { cancelWatchAvailability?: () => Promise<void> } }
  ).remote;
  try {
    void remote?.cancelWatchAvailability?.().catch(() => {});
  } catch {
    /* no remote playback on this element */
  }
}

/**
 * Puts a detached container back into the document, hidden, and returns the
 * holder to remove afterwards. Null when the container is connected or absent.
 */
function reattachForTeardown(containerEl: HTMLElement | null): HTMLElement | null {
  if (!containerEl || containerEl.isConnected) return null;
  try {
    const holder = document.createElement('div');
    holder.hidden = true;
    holder.setAttribute('aria-hidden', 'true');
    holder.setAttribute('data-player-teardown', '');
    holder.appendChild(containerEl);
    document.body.appendChild(holder);
    return holder;
  } catch {
    return null;
  }
}
