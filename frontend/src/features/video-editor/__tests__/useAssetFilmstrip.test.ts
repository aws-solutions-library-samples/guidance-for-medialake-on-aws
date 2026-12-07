/**
 * planFilmstripTiles — the pure layout the timeline uses to turn the 1s-cadence
 * filmstrip (thumbnails.vtt + frames in the Derived bucket) into positioned
 * tiles at the current zoom.
 *
 * Two regimes, by design:
 * - zoomed IN (a source second spans ≥ one frame width): one tile per source
 *   second, aligned to second boundaries — the renderer repeats the frame
 *   (repeat-x) to fill spans wider than one frame;
 * - zoomed OUT: full-width tiles side by side, each sampling the frame nearest
 *   its centre — every Nth second, frames stay fully visible.
 */

import { describe, expect, it } from 'vitest';
import { parseFilmstripVtt } from '@/shared/utils/filmstrip';
import { planFilmstripTiles } from '../hooks/useAssetFilmstrip';

const BASE_URL =
  'https://media.example/tenant/default/assets/a1/representations/rep-1/v1/thumbnails.vtt';
const DIR = 'https://media.example/tenant/default/assets/a1/representations/rep-1/v1/';

/** A filmstrip with 1s cues, mirroring the pipeline's output. */
function makeFilmstrip(seconds: number) {
  let vtt = 'WEBVTT\n\n';
  for (let i = 0; i < seconds; i += 1) {
    const start = `00:00:${String(i).padStart(2, '0')}.000`;
    const end = `00:00:${String(i + 1).padStart(2, '0')}.000`;
    vtt += `${i + 1}\n${start} --> ${end}\nframe_.${String(i).padStart(7, '0')}.jpg\n\n`;
  }
  return parseFilmstripVtt(vtt, BASE_URL);
}

const frame = (i: number) => `${DIR}frame_.${String(i).padStart(7, '0')}.jpg`;

// 48px tall tiles at 16/9 → one whole frame is ~85.33px wide.
const TILE_H = 48;
const ASPECT = 16 / 9;
const FRAME_W = TILE_H * ASPECT;

describe('planFilmstripTiles — zoomed in (second ≥ one frame width)', () => {
  it('lays one tile per source second, aligned to second boundaries', () => {
    // 4s clip at 100px per second (span 100px ≥ 85.33px frame).
    const tiles = planFilmstripTiles({
      filmstrip: makeFilmstrip(10),
      sourceInMs: 0,
      sourceOutMs: 4000,
      clipWidthPx: 400,
      tileHeightPx: TILE_H,
      aspect: ASPECT,
    });
    expect(tiles).toHaveLength(4);
    expect(tiles.map((t) => t.url)).toEqual([frame(0), frame(1), frame(2), frame(3)]);
    expect(tiles.map((t) => Math.round(t.leftPx))).toEqual([0, 100, 200, 300]);
    expect(tiles.every((t) => Math.round(t.widthPx) === 100)).toBe(true);
  });

  it('a second wider than one frame keeps ONE tile spanning it (renderer repeats the frame)', () => {
    // 2s clip at 300px per second — each second's span holds ~3.5 frame copies.
    const tiles = planFilmstripTiles({
      filmstrip: makeFilmstrip(10),
      sourceInMs: 0,
      sourceOutMs: 2000,
      clipWidthPx: 600,
      tileHeightPx: TILE_H,
      aspect: ASPECT,
    });
    expect(tiles).toHaveLength(2);
    expect(tiles[0]).toMatchObject({ leftPx: 0, widthPx: 300, url: frame(0) });
    expect(tiles[1]).toMatchObject({ leftPx: 300, widthPx: 300, url: frame(1) });
  });

  it('respects a trim: spans align to SOURCE seconds, offset from the trimmed in-point', () => {
    // Trimmed to 1500–3500ms at 200px/s: partial second 1 (500ms), full 2, partial 3.
    const tiles = planFilmstripTiles({
      filmstrip: makeFilmstrip(10),
      sourceInMs: 1500,
      sourceOutMs: 3500,
      clipWidthPx: 400,
      tileHeightPx: TILE_H,
      aspect: ASPECT,
    });
    expect(tiles.map((t) => t.url)).toEqual([frame(1), frame(2), frame(3)]);
    expect(tiles.map((t) => Math.round(t.leftPx))).toEqual([0, 100, 300]);
    expect(tiles.map((t) => Math.round(t.widthPx))).toEqual([100, 200, 100]);
  });
});

describe('planFilmstripTiles — zoomed out (second < one frame width)', () => {
  it('lays full-width tiles side by side sampling every Nth second', () => {
    // 60s clip squeezed into 300px → 5px/s; frame is ~85px so ~4 tiles.
    const tiles = planFilmstripTiles({
      filmstrip: makeFilmstrip(60),
      sourceInMs: 0,
      sourceOutMs: 60_000,
      clipWidthPx: 300,
      tileHeightPx: TILE_H,
      aspect: ASPECT,
    });
    expect(tiles).toHaveLength(Math.ceil(300 / FRAME_W));
    // Full frame width everywhere except the clip-edge remainder.
    for (const tile of tiles.slice(0, -1)) expect(tile.widthPx).toBeCloseTo(FRAME_W, 5);
    // Tiles sample increasing, distinct seconds across the clip.
    const seconds = tiles.map((t) => Number(/frame_\.(\d+)\.jpg/.exec(t.url)![1]));
    expect([...seconds].sort((a, b) => a - b)).toEqual(seconds);
    expect(new Set(seconds).size).toBe(seconds.length);
    // Last tile is clamped to the clip edge, never past it.
    const last = tiles[tiles.length - 1];
    expect(last.leftPx + last.widthPx).toBeLessThanOrEqual(300 + 1e-6);
  });

  it('clamps centre sampling inside the source range on the final partial tile', () => {
    const tiles = planFilmstripTiles({
      filmstrip: makeFilmstrip(5),
      sourceInMs: 0,
      sourceOutMs: 5000,
      clipWidthPx: 100, // 20px/s, frame ~85px → 2 tiles, second one mostly past the end
      tileHeightPx: TILE_H,
      aspect: ASPECT,
    });
    expect(tiles).toHaveLength(2);
    const seconds = tiles.map((t) => Number(/frame_\.(\d+)\.jpg/.exec(t.url)![1]));
    expect(seconds.every((s) => s >= 0 && s <= 4)).toBe(true);
  });
});

describe('planFilmstripTiles — degenerate inputs', () => {
  it('returns no tiles for an empty filmstrip, empty range, or zero width', () => {
    const filmstrip = makeFilmstrip(3);
    const empty = parseFilmstripVtt('WEBVTT\n\n', BASE_URL);
    const base = {
      sourceInMs: 0,
      sourceOutMs: 3000,
      clipWidthPx: 300,
      tileHeightPx: TILE_H,
      aspect: ASPECT,
    };
    expect(planFilmstripTiles({ ...base, filmstrip: empty })).toEqual([]);
    expect(planFilmstripTiles({ ...base, filmstrip, sourceOutMs: 0 })).toEqual([]);
    expect(planFilmstripTiles({ ...base, filmstrip, clipWidthPx: 0 })).toEqual([]);
  });
});
