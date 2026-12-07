/**
 * crop-select — displayed→master rect math.
 *
 * Locks in: the crop UI measures against the displayed derivative (the
 * viewing proxy) but the endpoint/node contract is MASTER pixel space —
 * toMasterRect scales and clamps (the coordinate model).
 */

import { describe, it, expect } from 'vitest';
import { toMasterRect } from '../crop-select/rect';

describe('toMasterRect', () => {
  it('scales displayed-proxy rects into master space', () => {
    // Proxy 1000px wide displays a 4000px master → scale 4.
    const rect = toMasterRect({ x: 100, y: 50, width: 250, height: 250 }, 1000, 800, 4000, 3200);
    expect(rect).toEqual({ x: 400, y: 200, width: 1000, height: 1000 });
  });

  it('identity when master dimensions are unknown (displayed = master)', () => {
    const rect = toMasterRect({ x: 10, y: 20, width: 300, height: 400 }, 1000, 800);
    expect(rect).toEqual({ x: 10, y: 20, width: 300, height: 400 });
  });

  it('clamps to master bounds (rounding can overshoot at edges)', () => {
    const rect = toMasterRect({ x: 900, y: 700, width: 200, height: 200 }, 1000, 800, 4000, 3200);
    expect(rect.x + rect.width).toBeLessThanOrEqual(4000);
    expect(rect.y + rect.height).toBeLessThanOrEqual(3200);
    expect(rect.width).toBeGreaterThanOrEqual(1);
    expect(rect.height).toBeGreaterThanOrEqual(1);
  });

  it('never yields negative origins or zero sizes', () => {
    const rect = toMasterRect({ x: -5, y: -5, width: 0.4, height: 0.4 }, 1000, 800, 2000, 1600);
    expect(rect.x).toBeGreaterThanOrEqual(0);
    expect(rect.y).toBeGreaterThanOrEqual(0);
    expect(rect.width).toBeGreaterThanOrEqual(1);
    expect(rect.height).toBeGreaterThanOrEqual(1);
  });
});
