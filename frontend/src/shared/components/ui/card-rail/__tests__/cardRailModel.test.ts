/**
 * `cardRailModel` — the rail's scroll arithmetic.
 *
 * This file carries the weight of the rail's correctness, because jsdom implements
 * no scroll layout: `scrollLeft` never moves, `scrollWidth` equals `clientWidth`,
 * and `scrollBy` does not exist. A component test can prove the rail *asked* to
 * scroll somewhere; only these can prove it asked for the right place.
 */
import { describe, expect, it } from 'vitest';

import {
  DEFAULT_AUTO_ADVANCE_MS,
  RAIL_PAGE_FRACTION,
  buildLoopedItems,
  cloneCountForViewport,
  edgeState,
  isClone,
  loopCorrection,
  pageDelta,
  seamIsReachable,
  shouldLoop,
} from '../cardRailModel';

describe('pageDelta', () => {
  it('travels most of a viewport, not all of it', () => {
    // Under 1.0 on purpose: at exactly one viewport nothing visible carries over
    // and the movement reads as a page swap rather than a scroll.
    expect(pageDelta(1000)).toBe(880);
    expect(RAIL_PAGE_FRACTION).toBeLessThan(1);
  });

  it('honours an explicit fraction', () => {
    expect(pageDelta(1000, 0.5)).toBe(500);
  });

  it('returns 0 for an unmeasured container rather than a bogus distance', () => {
    // Before layout, `clientWidth` is 0. Scrolling by a made-up amount would move
    // the rail somewhere no card is.
    expect(pageDelta(0)).toBe(0);
    expect(pageDelta(-1)).toBe(0);
    expect(pageDelta(Number.NaN)).toBe(0);
  });

  it('never rounds a real width down to nothing', () => {
    expect(pageDelta(1)).toBe(1);
  });
});

describe('loopCorrection', () => {
  const geometry = { leadWidth: 300, realWidth: 900 };

  it('leaves a position on real content alone', () => {
    expect(loopCorrection(300, geometry)).toBeNull();
    expect(loopCorrection(700, geometry)).toBeNull();
    // The last pixel of the real run.
    expect(loopCorrection(1199, geometry)).toBeNull();
  });

  it('jumps forward one loop when scrolled into the cloned tail', () => {
    // 299 is inside the lead clones; its original sits one real run to the right.
    expect(loopCorrection(299, geometry)).toBe(1199);
    expect(loopCorrection(0, geometry)).toBe(900);
  });

  it('jumps back one loop on reaching the cloned head', () => {
    // `>=`, not `>`: at exactly leadWidth+realWidth the first clone is flush left,
    // so this is already a duplicate of the first real card.
    expect(loopCorrection(1200, geometry)).toBe(300);
    expect(loopCorrection(1500, geometry)).toBe(600);
  });

  it('refuses to correct against an unmeasured rail', () => {
    // A zero-width real run would send scrollLeft nowhere, forever.
    expect(loopCorrection(50, { leadWidth: 300, realWidth: 0 })).toBeNull();
    expect(loopCorrection(50, { leadWidth: 300, realWidth: Number.NaN })).toBeNull();
    expect(loopCorrection(Number.NaN, geometry)).toBeNull();
  });

  it('shifts by exactly one real run, so snap alignment survives', () => {
    const corrected = loopCorrection(120, geometry);
    expect(corrected! - 120).toBe(geometry.realWidth);
  });
});

describe('edgeState', () => {
  it('reports both edges for a rail with nothing to scroll', () => {
    // Not written as `!atStart`: a rail that fits has run out of travel in both
    // directions at once, and both arrows should be disabled.
    expect(edgeState(0, 500, 500)).toEqual({ atStart: true, atEnd: true });
  });

  it('reports the start, the middle and the end', () => {
    expect(edgeState(0, 1500, 500)).toEqual({ atStart: true, atEnd: false });
    expect(edgeState(400, 1500, 500)).toEqual({ atStart: false, atEnd: false });
    expect(edgeState(1000, 1500, 500)).toEqual({ atStart: false, atEnd: true });
  });

  it('tolerates sub-pixel scroll positions at the edges', () => {
    // Fractional scroll offsets are normal after a snap; an exact comparison would
    // leave an arrow enabled that has nowhere to go.
    expect(edgeState(1.5, 1500, 500).atStart).toBe(true);
    expect(edgeState(999, 1500, 500).atEnd).toBe(true);
  });
});

describe('shouldLoop', () => {
  it('loops once there is more than a page to loop through', () => {
    expect(shouldLoop(9, 3)).toBe(true);
    expect(shouldLoop(4, 3)).toBe(true);
  });

  it('refuses when there is not a full page to clone', () => {
    // Cloning here would put the same card on screen twice inside one viewport,
    // which reads as a duplication bug rather than continuity.
    expect(shouldLoop(3, 3)).toBe(false);
    expect(shouldLoop(1, 3)).toBe(false);
    expect(shouldLoop(0, 3)).toBe(false);
  });

  it('refuses when no clones were asked for', () => {
    expect(shouldLoop(9, 0)).toBe(false);
  });
});

describe('buildLoopedItems', () => {
  const items = ['a', 'b', 'c', 'd', 'e'];
  const keyOf = (item: string) => item;

  it('lays the rail out as cloned tail, real run, cloned head', () => {
    const slots = buildLoopedItems(items, keyOf, 2);
    expect(slots.map((s) => s.item)).toEqual([
      // last 2, so scrolling left off the first card reveals the END of the list
      'd',
      'e',
      'a',
      'b',
      'c',
      'd',
      'e',
      // first 2, so scrolling right off the last reveals the BEGINNING
      'a',
      'b',
    ]);
    expect(slots.map((s) => s.kind)).toEqual([
      'lead',
      'lead',
      'real',
      'real',
      'real',
      'real',
      'real',
      'trail',
      'trail',
    ]);
  });

  it('gives clones keys that cannot collide with the real items', () => {
    const slots = buildLoopedItems(items, keyOf, 2);
    expect(new Set(slots.map((s) => s.key)).size).toBe(slots.length);
    expect(slots.filter((s) => s.key === 'a')).toHaveLength(1);
  });

  it('returns the plain list when looping is not warranted', () => {
    const slots = buildLoopedItems(['a', 'b'], keyOf, 3);
    expect(slots.map((s) => s.item)).toEqual(['a', 'b']);
    expect(slots.every((s) => s.kind === 'real')).toBe(true);
  });

  it('handles an empty list', () => {
    expect(buildLoopedItems([], keyOf, 3)).toEqual([]);
  });

  it('marks exactly the clones as clones', () => {
    const slots = buildLoopedItems(items, keyOf, 2);
    expect(slots.filter(isClone)).toHaveLength(4);
    expect(slots.filter((s) => !isClone(s)).map((s) => s.item)).toEqual(items);
  });
});

describe('interval', () => {
  it('dwells long enough to read a card, without feeling stalled', () => {
    // A tuned value, bracketed rather than pinned: the constraint is comprehension
    // at one end and liveliness at the other, and the exact number is a judgement
    // inside that band. The bracket is here to catch an accidental 500ms — which
    // would make the rail unreadable AND unusable, since content would move out
    // from under a pointer heading for it.
    expect(DEFAULT_AUTO_ADVANCE_MS).toBeGreaterThanOrEqual(4_000);
    expect(DEFAULT_AUTO_ADVANCE_MS).toBeLessThanOrEqual(12_000);
  });
});

describe('seam reachability — the invariant the first version got wrong', () => {
  /**
   * The bug this pins, stated once.
   *
   * Correction fires at `scrollLeft >= leadWidth + realWidth`, but the browser
   * clamps `scrollLeft` to `scrollWidth - clientWidth`. Since `scrollWidth` is
   * `lead + real + trail`, the threshold is reachable only when
   * `trail >= clientWidth` — the cloned run must be at least a viewport wide.
   *
   * The first version cloned "one page" (4 cards). On a 636px window that was
   * 1088px of clones and it looped fine. On a 1452px window it was 1200px of clones
   * against a 1452px viewport: the rail scrolled to its end 252px short of the
   * threshold and just stopped. Measured live, not hypothesised.
   */
  it('is unreachable when the cloned run is narrower than the viewport', () => {
    // The exact numbers from the broken rail.
    expect(seamIsReachable(1200, 1452)).toBe(false);
  });

  it('is reachable once the cloned run covers a viewport', () => {
    expect(seamIsReachable(1452, 1452)).toBe(true);
    expect(seamIsReachable(1824, 1452)).toBe(true);
  });

  it('clones enough to cover the viewport, plus a margin', () => {
    // 1452px viewport, 304px slot pitch: 4.78 slots, so 5 to cover it and 6 with
    // the margin that keeps the threshold strictly rather than exactly reachable.
    expect(cloneCountForViewport(1452, 304, 1)).toBe(6);
  });

  it('produces a count that actually satisfies the invariant', () => {
    // The two functions have to agree, or the fix does not hold.
    for (const clientWidth of [320, 636, 1000, 1452, 1920, 2560]) {
      for (const pitch of [200, 272, 304, 400]) {
        const clones = cloneCountForViewport(clientWidth, pitch, 1);
        expect(
          seamIsReachable(clones * pitch, clientWidth),
          `${clones} clones of ${pitch}px must cover a ${clientWidth}px viewport`
        ).toBe(true);
      }
    }
  });

  it('never drops below the caller’s floor', () => {
    // A narrow window still needs enough clones to cover the visible cards.
    expect(cloneCountForViewport(100, 304, 4)).toBe(4);
  });

  it('falls back to the floor when the viewport cannot be measured yet', () => {
    // Pre-layout, `clientWidth` is 0 and the pitch is unknown. Guessing a count
    // from that would render a clone run of the wrong size and re-park the rail
    // onto the wrong card.
    expect(cloneCountForViewport(0, 0, 4)).toBe(4);
    expect(cloneCountForViewport(Number.NaN, 304, 4)).toBe(4);
    expect(cloneCountForViewport(1452, -1, 4)).toBe(4);
  });

  it('stops looping when the list is too short to cover a viewport', () => {
    // With 7 items and a viewport wanting 8 clones, no amount of cloning covers it
    // without showing the same card twice on screen. Not looping is the honest
    // answer; the arrows disable at the ends instead.
    const clones = cloneCountForViewport(2400, 304, 4);
    expect(clones).toBeGreaterThan(7);
    expect(shouldLoop(7, clones)).toBe(false);
  });
});
