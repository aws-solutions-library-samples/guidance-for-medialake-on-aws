/**
 * Geometry projection tests.
 *
 * The overlay renders exclusively from normalised 0–1 geometry projected through
 * the content rect. These tests prove the round-trip is stable and — critically
 * — that a RESIZE of the content rect re-projects the same normalised values to
 * new pixels WITHOUT corrupting them (the annotation-resize invariant).
 */

import { describe, it, expect } from 'vitest';
import {
  clamp01,
  containRect,
  fromNormalized,
  projectRegion,
  regionFromPixels,
  toNormalized,
} from '../geometry';
import type { ContentRect } from '../types';

const rect: ContentRect = { left: 100, top: 50, width: 400, height: 200 };

describe('geometry — normalised projection', () => {
  it('clamps normalised values into 0–1', () => {
    expect(clamp01(-0.5)).toBe(0);
    expect(clamp01(0.5)).toBe(0.5);
    expect(clamp01(1.5)).toBe(1);
  });

  it('toNormalized maps a content-rect point to 0–1', () => {
    // Centre of the rect → (0.5, 0.5).
    expect(toNormalized(rect, { x: 300, y: 150 })).toEqual({ x: 0.5, y: 0.5 });
    // Top-left corner → (0, 0).
    expect(toNormalized(rect, { x: 100, y: 50 })).toEqual({ x: 0, y: 0 });
  });

  it('clamps points outside the content rect to the edge', () => {
    expect(toNormalized(rect, { x: 0, y: 0 })).toEqual({ x: 0, y: 0 });
    expect(toNormalized(rect, { x: 9999, y: 9999 })).toEqual({ x: 1, y: 1 });
  });

  it('fromNormalized is the inverse of toNormalized', () => {
    const point = { x: 240, y: 130 };
    const norm = toNormalized(rect, point);
    expect(fromNormalized(rect, norm)).toEqual(point);
  });

  it('resize does not corrupt stored normalised geometry (the key invariant)', () => {
    // A region drawn at one size…
    const region = regionFromPixels(rect, { x: 200, y: 100 }, { x: 300, y: 150 });
    // region is normalised: x=0.25, y=0.25, w=0.25, h=0.25
    expect(region).toEqual({ x: 0.25, y: 0.25, width: 0.25, height: 0.25 });

    // …re-projected through a DIFFERENT (resized) content rect stays proportional.
    const resized: ContentRect = { left: 0, top: 0, width: 800, height: 400 };
    const box = projectRegion(resized, region);
    expect(box).toEqual({ left: 200, top: 100, width: 200, height: 100 });

    // The stored normalised region is unchanged (no pixel state leaked in).
    expect(region).toEqual({ x: 0.25, y: 0.25, width: 0.25, height: 0.25 });
  });

  it('regionFromPixels normalises corner ordering (drag up-left)', () => {
    const a = regionFromPixels(rect, { x: 300, y: 150 }, { x: 200, y: 100 });
    const b = regionFromPixels(rect, { x: 200, y: 100 }, { x: 300, y: 150 });
    expect(a).toEqual(b);
  });
});

describe('geometry — containRect (letterbox exclusion)', () => {
  it('letterboxes a wide media in a square container (bars top/bottom)', () => {
    // 16:9 media (say 1600×900) in a 400×400 container.
    const r = containRect(400, 400, 1600, 900);
    expect(r.width).toBe(400);
    expect(r.height).toBeCloseTo(225);
    expect(r.left).toBe(0);
    expect(r.top).toBeCloseTo(87.5); // (400-225)/2
  });

  it('pillarboxes a tall media in a wide container (bars left/right)', () => {
    // 9:16 media in a 400×200 container.
    const r = containRect(400, 200, 900, 1600);
    expect(r.height).toBe(200);
    expect(r.width).toBeCloseTo(112.5);
    expect(r.top).toBe(0);
    expect(r.left).toBeCloseTo(143.75);
  });

  it('falls back to the container box for unknown media dimensions', () => {
    expect(containRect(400, 200, 0, 0)).toEqual({ left: 0, top: 0, width: 400, height: 200 });
  });
});
