/**
 * Positioning rules for portalled canvas overlays.
 *
 * These are the rules that decide whether a port card is readable or half off
 * the screen, so they are tested on the numbers rather than by eye.
 */

import { describe, it, expect, beforeAll } from 'vitest';
import { anchorAtPoint, anchorOf, anchorRowIn, overlayStyle } from '../overlayAnchor';

beforeAll(() => {
  // jsdom defaults to 1024×768; pin it so the flip thresholds are explicit.
  window.innerWidth = 1600;
  window.innerHeight = 1000;
});

describe('anchors', () => {
  it('reads an element rect in screen space', () => {
    const el = document.createElement('div');
    el.getBoundingClientRect = () => ({ top: 100, bottom: 124, left: 200, right: 320 }) as DOMRect;
    expect(anchorOf(el)).toEqual({ top: 100, bottom: 124, left: 200, right: 320 });
  });

  it('treats a point as a zero-size box', () => {
    expect(anchorAtPoint(40, 60)).toEqual({ top: 60, bottom: 60, left: 40, right: 40 });
  });

  it('takes the row for vertical extent and the container for horizontal', () => {
    const node = document.createElement('div');
    node.className = 'react-flow__node';
    node.getBoundingClientRect = () => ({ top: 90, bottom: 200, left: 180, right: 400 }) as DOMRect;
    const row = document.createElement('span');
    row.getBoundingClientRect = () => ({ top: 140, bottom: 164, left: 260, right: 330 }) as DOMRect;
    node.appendChild(row);

    // The card clears the node edge (180/400), not the label edge (260/330) —
    // otherwise it covers the handle the user is about to drag from.
    expect(anchorRowIn(row, '.react-flow__node')).toEqual({
      top: 140,
      bottom: 164,
      left: 180,
      right: 400,
    });
  });

  it('falls back to the row when the container is missing', () => {
    const orphan = document.createElement('span');
    orphan.getBoundingClientRect = () => ({ top: 1, bottom: 2, left: 3, right: 4 }) as DOMRect;
    expect(anchorRowIn(orphan, '.nope')).toEqual({ top: 1, bottom: 2, left: 3, right: 4 });
  });
});

describe('overlayStyle', () => {
  it('always positions fixed — it is portalled outside the transformed viewport', () => {
    expect(overlayStyle(anchorAtPoint(10, 10), 'right').position).toBe('fixed');
  });

  it('places a right-side card past the anchor and a left-side card before it', () => {
    const anchor = { top: 200, bottom: 224, left: 500, right: 620 };
    expect(overlayStyle(anchor, 'right').left).toBe(630);
    // 1600 - 500 + 10: the card's right edge is 10px clear of the anchor's left.
    expect(overlayStyle(anchor, 'left').right).toBe(1110);
  });

  it('grows downward from a high port, and is pinned by its bottom for a low one', () => {
    const high = overlayStyle({ top: 150, bottom: 174, left: 0, right: 10 }, 'right');
    expect(high.top).toBe(140);
    expect(high.bottom).toBeUndefined();

    // Past 55% of the window a long field list would run off the bottom edge.
    const low = overlayStyle({ top: 900, bottom: 924, left: 0, right: 10 }, 'right');
    expect(low.bottom).toBe(66);
    expect(low.top).toBeUndefined();
  });

  it('centres an above-placed card on its anchor and sits it clear of the line', () => {
    const style = overlayStyle(anchorAtPoint(800, 400), 'above');
    expect(style.left).toBe(800);
    expect(style.transform).toBe('translateX(-50%)');
    expect(style.bottom).toBe(610);
  });

  it('falls below when there is no room above', () => {
    const style = overlayStyle(anchorAtPoint(800, 120), 'above');
    expect(style.top).toBe(130);
    expect(style.bottom).toBeUndefined();
  });

  it('never positions off the window edge', () => {
    const offscreen = overlayStyle({ top: -50, bottom: -20, left: -80, right: -40 }, 'right');
    expect(Number(offscreen.left)).toBeGreaterThanOrEqual(8);
    expect(Number(offscreen.top)).toBeGreaterThanOrEqual(8);
  });
});
