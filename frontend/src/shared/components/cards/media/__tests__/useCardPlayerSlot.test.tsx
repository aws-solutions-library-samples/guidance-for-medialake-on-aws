/**
 * The two gates that decide whether a card may hold a live media player.
 *
 * The leak this replaced had a specific shape: the renderers set `inView` true on
 * first intersection and then called `observer.disconnect()`, so the flag could
 * never go back to false. A card that drifted through the preload margin kept a
 * full HLS player alive for as long as its virtualized row stayed mounted. These
 * tests pin BOTH directions of visibility.
 *
 * Visibility is now also the CLAIM — a visible card asks for a player by itself,
 * which is what makes a scrolled grid load without being hovered. What bounds it
 * is the pool's ceiling, not a hover, so these tests assert admission on scroll
 * and eviction past the ceiling rather than a single occupied slot.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { useEffect } from 'react';
import { render, act } from '@testing-library/react';
import { HOVER_DWELL_MS, useCardPlayerSlot, type CardPlayerSlot } from '../useCardPlayerSlot';
import {
  MAX_LIVE_CARD_PLAYERS,
  __resetActiveCardPlayerForTests,
  getActiveCardPlayerSnapshot,
} from '../activeCardPlayer';

// A controllable IntersectionObserver

type ObserverCallback = (entries: { isIntersecting: boolean }[]) => void;

let callbacks: ObserverCallback[] = [];
let disconnectCount = 0;

class MockIntersectionObserver {
  constructor(cb: ObserverCallback) {
    callbacks.push(cb);
  }
  observe() {}
  unobserve() {}
  disconnect() {
    disconnectCount += 1;
  }
  takeRecords() {
    return [];
  }
}

/** Drive every live observer, as the browser would on scroll. */
function setIntersecting(isIntersecting: boolean) {
  act(() => {
    for (const cb of callbacks) cb([{ isIntersecting }]);
  });
}

beforeEach(() => {
  callbacks = [];
  disconnectCount = 0;
  __resetActiveCardPlayerForTests();
  vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/**
 * Renders a card whose wrapper ref is attached DURING render, as a real
 * component does — the observer effect runs once and must find the element.
 */
function renderSlot(playerId: string, options: { armOn?: 'in-view' | 'hover' } = {}) {
  // A plain closure variable, deliberately not named `.current` — React
  // Compiler's lint treats a `.current` field as a ref and rejects reading it
  // around render.
  let latest: CardPlayerSlot | null = null;

  function Harness() {
    // Destructured at the call site, matching how the real renderers consume this
    // hook — React Compiler's lint accepts `ref={wrapperRef}` from a direct
    // binding but flags `ref={slot.wrapperRef}` as reading a ref during render.
    const { wrapperRef, shouldMountPlayer, inView, slotProps, setPlaying } = useCardPlayerSlot(
      playerId,
      options
    );
    // Captured in an effect, not during render: an effect with no dep array runs
    // after every render, so this is always current once `act` has flushed.
    useEffect(() => {
      latest = { wrapperRef, shouldMountPlayer, inView, slotProps, setPlaying };
    });
    return <div ref={wrapperRef} data-testid={playerId} />;
  }

  const view = render(<Harness />);
  return {
    /** Always the latest slot value. */
    get slot(): CardPlayerSlot {
      if (!latest) throw new Error('slot not rendered');
      return latest;
    },
    unmount: view.unmount,
  };
}

const live = () => [...getActiveCardPlayerSnapshot().liveIds];

describe('visibility is bidirectional', () => {
  it('does not mount a player before the card is visible', () => {
    const card = renderSlot('card-a');
    act(() => card.slot.slotProps.onPointerEnter());
    // Holds a place, but is off screen — nothing to decode yet.
    expect(live()).toContain('card-a');
    expect(card.slot.shouldMountPlayer).toBe(false);
  });

  it('mounts on becoming visible, with NO hover — the point of the pool', () => {
    const card = renderSlot('card-a');
    setIntersecting(true);
    expect(card.slot.shouldMountPlayer).toBe(true);
  });

  it('UNMOUNTS the player when the card scrolls away — the leak', () => {
    const card = renderSlot('card-a');
    setIntersecting(true);
    expect(card.slot.shouldMountPlayer).toBe(true);

    setIntersecting(false);

    // The old code latched here and kept the decoder alive indefinitely.
    expect(card.slot.shouldMountPlayer).toBe(false);
    // Scrolling away also gives the place back, so cards now on screen can use it.
    expect(live()).not.toContain('card-a');
  });

  it('can come back into view after leaving, repeatedly', () => {
    const card = renderSlot('card-a');
    setIntersecting(true);
    expect(card.slot.shouldMountPlayer).toBe(true);

    setIntersecting(false);
    expect(card.slot.shouldMountPlayer).toBe(false);

    setIntersecting(true);
    expect(card.slot.shouldMountPlayer).toBe(true);
  });

  it('keeps the observer connected instead of disconnecting on first sight', () => {
    renderSlot('card-a');
    setIntersecting(true);
    // Disconnecting after the first intersection is exactly what made the flag
    // one-way. Only unmount may disconnect.
    expect(disconnectCount).toBe(0);
  });
});

describe('visibility is bounded by the pool, not by one slot', () => {
  it('lets SEVERAL visible cards mount at once', () => {
    // The behaviour a cap of one made impossible, and the reason a grid used to
    // show nothing but posters until the mouse landed on a card.
    const a = renderSlot('card-a');
    const b = renderSlot('card-b');
    setIntersecting(true);

    expect(a.slot.shouldMountPlayer).toBe(true);
    expect(b.slot.shouldMountPlayer).toBe(true);
  });

  it('stops mounting past the ceiling, and drops the OLDEST card', () => {
    // The safety property, from the consumer's side: a wide grid can put a dozen
    // cards on screen and every one of them claims.
    const cards = Array.from({ length: MAX_LIVE_CARD_PLAYERS + 2 }, (_, i) =>
      renderSlot(`card-${i}`)
    );
    setIntersecting(true);

    const mounted = cards.filter((c) => c.slot.shouldMountPlayer);
    expect(mounted).toHaveLength(MAX_LIVE_CARD_PLAYERS);
    // Claims arrive in mount order, so the first cards are the oldest.
    expect(cards[0].slot.shouldMountPlayer).toBe(false);
    expect(cards[cards.length - 1].slot.shouldMountPlayer).toBe(true);
  });

  it('hovering an evicted card brings it back by promoting it', () => {
    const cards = Array.from({ length: MAX_LIVE_CARD_PLAYERS + 1 }, (_, i) =>
      renderSlot(`card-${i}`)
    );
    setIntersecting(true);
    expect(cards[0].slot.shouldMountPlayer).toBe(false);

    act(() => cards[0].slot.slotProps.onPointerEnter());

    expect(cards[0].slot.shouldMountPlayer).toBe(true);
  });
});

describe('slot hygiene', () => {
  it('releases its place on unmount, so the pool is never stranded', () => {
    const card = renderSlot('card-a');
    act(() => card.slot.slotProps.onPointerEnter());
    expect(live()).toContain('card-a');

    act(() => card.unmount());

    // Places held by cards that no longer exist would shrink the pool until no
    // card on screen could mount anything.
    expect(live()).not.toContain('card-a');
  });

  it('disconnects its observer on unmount', () => {
    const card = renderSlot('card-a');
    act(() => card.unmount());
    expect(disconnectCount).toBeGreaterThan(0);
  });

  it('keeps a PLAYING card mounted while the pool churns past it', () => {
    // The property hover-protection used to provide, restated for a pool: a card
    // the user started must survive other cards scrolling in, however old it gets.
    const playing = renderSlot('playing');
    setIntersecting(true);
    act(() => playing.slot.setPlaying(true));

    const others = Array.from({ length: MAX_LIVE_CARD_PLAYERS * 2 }, (_, i) =>
      renderSlot(`later-${i}`)
    );
    setIntersecting(true);

    expect(playing.slot.shouldMountPlayer).toBe(true);
    expect(others.filter((c) => c.slot.shouldMountPlayer).length).toBeLessThanOrEqual(
      MAX_LIVE_CARD_PLAYERS - 1
    );
  });
});

/**
 * `hover` mode, for a surface whose STILL is the answer.
 *
 * An entity card's poster is the frame at that entity's own moment, so arming a player
 * because the card scrolled past replaced a correct picture with a black box while the
 * engine loaded and seeked. Visibility alone must not mount an engine there.
 */
describe('armOn: hover', () => {
  it('does NOT mount on becoming visible — the in-view default would have', () => {
    const card = renderSlot('card-a', { armOn: 'hover' });

    setIntersecting(true);

    expect(card.slot.shouldMountPlayer).toBe(false);
  });

  it('mounts once the reader rests the pointer on it', () => {
    vi.useFakeTimers();
    try {
      const card = renderSlot('card-a', { armOn: 'hover' });
      setIntersecting(true);

      act(() => card.slot.slotProps.onPointerEnter());
      act(() => {
        vi.advanceTimersByTime(HOVER_DWELL_MS);
      });

      expect(card.slot.shouldMountPlayer).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('mounts on keyboard focus too, so it is not pointer-only', () => {
    const card = renderSlot('card-a', { armOn: 'hover' });
    setIntersecting(true);

    act(() => card.slot.slotProps.onFocus());

    expect(card.slot.shouldMountPlayer).toBe(true);
  });

  it('forgets the hover when the card leaves the viewport', () => {
    const card = renderSlot('card-a', { armOn: 'hover' });
    setIntersecting(true);
    act(() => card.slot.slotProps.onFocus());
    expect(card.slot.shouldMountPlayer).toBe(true);

    setIntersecting(false);
    setIntersecting(true);

    // Back on screen, never re-pointed at: still a still.
    expect(card.slot.shouldMountPlayer).toBe(false);
  });

  it('does not mount for a pointer that is only passing through', () => {
    vi.useFakeTimers();
    try {
      const card = renderSlot('card-a', { armOn: 'hover' });
      setIntersecting(true);

      act(() => card.slot.slotProps.onPointerEnter());
      act(() => {
        vi.advanceTimersByTime(HOVER_DWELL_MS - 1);
      });
      act(() => card.slot.slotProps.onPointerLeave());
      act(() => {
        vi.advanceTimersByTime(HOVER_DWELL_MS * 2);
      });

      expect(card.slot.shouldMountPlayer).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('mounts at once on a press — an explicit act needs no dwell', () => {
    const card = renderSlot('card-a', { armOn: 'hover' });
    setIntersecting(true);

    act(() => card.slot.slotProps.onPointerDown());

    expect(card.slot.shouldMountPlayer).toBe(true);
  });

  it('does not fire a pending dwell into an unmounted card', () => {
    vi.useFakeTimers();
    try {
      const card = renderSlot('card-a', { armOn: 'hover' });
      setIntersecting(true);
      act(() => card.slot.slotProps.onPointerEnter());
      card.unmount();

      expect(() => {
        act(() => {
          vi.advanceTimersByTime(HOVER_DWELL_MS * 2);
        });
      }).not.toThrow();
      expect(live()).not.toContain('card-a');
    } finally {
      vi.useRealTimers();
    }
  });

  it('forgets a pending dwell when the card scrolls away before it elapses', () => {
    vi.useFakeTimers();
    try {
      const card = renderSlot('card-a', { armOn: 'hover' });
      setIntersecting(true);
      act(() => card.slot.slotProps.onPointerEnter());

      setIntersecting(false);
      act(() => {
        vi.advanceTimersByTime(HOVER_DWELL_MS * 2);
      });
      setIntersecting(true);

      expect(card.slot.shouldMountPlayer).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('leaves the in-view default alone', () => {
    const card = renderSlot('card-a');

    setIntersecting(true);

    expect(card.slot.shouldMountPlayer).toBe(true);
  });
});

describe('inView', () => {
  it('reports visibility on its own, whatever the arming mode or pool says', () => {
    const card = renderSlot('card-a', { armOn: 'hover' });
    expect(card.slot.inView).toBe(false);

    setIntersecting(true);
    expect(card.slot.inView).toBe(true);
    expect(card.slot.shouldMountPlayer).toBe(false);

    setIntersecting(false);
    expect(card.slot.inView).toBe(false);
  });
});

describe('in-view mode ignores the dwell', () => {
  it('claims immediately on pointer enter, exactly as before', () => {
    const card = renderSlot('card-a');
    setIntersecting(true);

    act(() => card.slot.slotProps.onPointerEnter());

    expect(card.slot.shouldMountPlayer).toBe(true);
  });
});
