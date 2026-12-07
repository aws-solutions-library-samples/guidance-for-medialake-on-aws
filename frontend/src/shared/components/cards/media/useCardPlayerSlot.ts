/**
 * Whether a card may mount a live media player: in view AND holding a place in the
 * pool. Both directions matter — an earlier version latched `inView` true and
 * disconnected the observer, so a card that drifted past the margin kept its player
 * for as long as its virtualized row stayed mounted.
 *
 * Rooted at the VIEWPORT, not the app scroll element: an element root is not clipped
 * to the window, and the grid's scroll container is as tall as its content, so every
 * rendered card reported itself visible.
 */

import { useEffect, useRef, useState } from 'react';
import { useActiveCardPlayerActions, useHoldsCardPlayerSlot } from './activeCardPlayer';

/** Preload distance either side of the viewport. */
const ROOT_MARGIN = '300px';

/**
 * How long a pointer must rest on a card in `hover` mode before it counts as intent.
 *
 * A player is an engine (the library, its chroming, a media connection), not an image: sweeping
 * the pointer across a grid on the way to something else must not build one under every card it
 * crosses. Keyboard focus and a press are explicit and take effect immediately.
 */
export const HOVER_DWELL_MS = 150;

/**
 * When a card may mount its player.
 *
 * `in-view` is the assets-grid behaviour: a visible card arms, so a scrolled grid shows
 * moving thumbnails. `hover` requires an explicit pointer or keyboard intent on top of
 * visibility, which is what a surface wants when the still is the point — an entity card
 * whose poster is the frame at that entity's own moment has already said everything, and
 * arming a player over it replaces a correct picture with a black box while the engine
 * loads and seeks.
 */
export type CardPlayerArmOn = 'in-view' | 'hover';

export interface CardPlayerSlot {
  /** Attach to the card's media wrapper; observed for visibility. */
  wrapperRef: React.RefObject<HTMLDivElement | null>;
  /** Visible and holding a place in the pool. */
  shouldMountPlayer: boolean;
  /**
   * Within the preload margin of the viewport — regardless of the pool or any intent. For work
   * that should happen only for cards the reader can (nearly) see, such as looking up a poster.
   */
  inView: boolean;
  /** Spread onto the wrapper. Press claims with `force`. */
  slotProps: {
    onPointerEnter: () => void;
    onPointerLeave: () => void;
    onFocus: () => void;
    onPointerDown: () => void;
  };
  /** Report playback so a playing card is not evicted. */
  setPlaying: (playing: boolean) => void;
}

export function useCardPlayerSlot(
  playerId: string,
  options: { armOn?: CardPlayerArmOn } = {}
): CardPlayerSlot {
  const armOn = options.armOn ?? 'in-view';
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const [inView, setInView] = useState(false);
  /**
   * An explicit pointer/keyboard intent. Only consulted in `hover` mode, and cleared when
   * the card leaves the viewport so scrolling away and back does not count as a second
   * intent.
   */
  const [intent, setIntent] = useState(false);
  const holdsSlot = useHoldsCardPlayerSlot(playerId);
  const { claim, release, pin, unpin } = useActiveCardPlayerActions();
  const dwellTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const clearDwell = () => {
    if (dwellTimer.current) clearTimeout(dwellTimer.current);
    dwellTimer.current = null;
  };
  // A pending dwell must not fire into an unmounted card.
  useEffect(() => clearDwell, []);

  // Stays connected: disconnecting on first intersection is what latched.
  useEffect(() => {
    const el = wrapperRef.current;
    if (!el) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries.some((entry) => entry.isIntersecting);
        setInView(visible);
        // Cleared HERE rather than in an effect on `inView`: leaving the viewport forgets
        // the hover, so scrolling away and back does not count as a second intent.
        if (!visible) {
          setIntent(false);
          clearDwell();
        }
      },
      { root: null, rootMargin: ROOT_MARGIN }
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  /*
    Visibility both claims and releases, exactly as before — and deliberately NOT gated on
    `intent`. Holding a place in the pool is cheap (it decodes nothing); what `hover` mode
    changes is whether the card MOUNTS an engine, which is `shouldMountPlayer` below. An
    earlier cut put `intent` in these deps and the effect then released the place a
    pointer-enter had just claimed, so a hover armed nothing.
  */
  useEffect(() => {
    if (inView) claim(playerId);
    else release(playerId);
  }, [inView, playerId, claim, release]);

  // Or the place is stranded on a card that no longer exists.
  useEffect(() => () => release(playerId), [playerId, release]);

  return {
    wrapperRef,
    shouldMountPlayer: (armOn === 'hover' ? inView && intent : inView) && holdsSlot,
    inView,
    slotProps: {
      onPointerEnter: () => {
        if (armOn !== 'hover') {
          setIntent(true);
          claim(playerId);
          return;
        }
        // In hover mode a resting pointer is intent; a passing one is not.
        clearDwell();
        dwellTimer.current = setTimeout(() => {
          dwellTimer.current = null;
          setIntent(true);
          claim(playerId);
        }, HOVER_DWELL_MS);
      },
      onPointerLeave: clearDwell,
      onFocus: () => {
        clearDwell();
        setIntent(true);
        claim(playerId);
      },
      onPointerDown: () => {
        clearDwell();
        setIntent(true);
        claim(playerId, true);
      },
    },
    setPlaying: (playing: boolean) => (playing ? pin(playerId) : unpin(playerId)),
  };
}
