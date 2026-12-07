/**
 * Pure normalised-geometry projection.
 *
 * The overlay renders exclusively from normalised 0–1 geometry, projecting it
 * through the active viewer's content rect. These helpers are the single place
 * the pixel↔normalised conversion lives; they are pure functions of a
 * {@link ContentRect} so they can be unit-tested without a DOM and reused by
 * every viewer's `toNormalized`/`fromNormalized` implementation.
 *
 * The container for projection is ALWAYS the content rect (media pixels, zoom
 * applied, letterbox excluded) — never the DOM container. A resize that changes
 * the content rect re-projects the same normalised geometry to new pixels
 * without corrupting the stored 0–1 values.
 */

import type { ContentRect, NormalizedPoint, PixelPoint, RegionBox } from './geometry-types';

/** Clamp to the 0–1 range (normalised space never escapes the content rect). */
export function clamp01(value: number): number {
  if (value < 0) return 0;
  if (value > 1) return 1;
  return value;
}

/**
 * Convert a viewport-pixel point to a normalised 0–1 point within `rect`.
 * Points outside the content rect clamp to the edge (RV-2 keeps geometry in-bounds).
 */
export function toNormalized(rect: ContentRect, point: PixelPoint): NormalizedPoint {
  if (rect.width <= 0 || rect.height <= 0) return { x: 0, y: 0 };
  return {
    x: clamp01((point.x - rect.left) / rect.width),
    y: clamp01((point.y - rect.top) / rect.height),
  };
}

/** Convert a normalised 0–1 point to a viewport-pixel point within `rect`. */
export function fromNormalized(rect: ContentRect, point: NormalizedPoint): PixelPoint {
  return {
    x: rect.left + point.x * rect.width,
    y: rect.top + point.y * rect.height,
  };
}

/**
 * Project a normalised region box to a pixel box *relative to the content rect's
 * own origin* (i.e. suitable for absolute-positioning an overlay child whose
 * container is the content rect). Returns `left/top/width/height` in px.
 */
export function projectRegion(
  rect: ContentRect,
  region: RegionBox
): { left: number; top: number; width: number; height: number } {
  return {
    left: region.x * rect.width,
    top: region.y * rect.height,
    width: region.width * rect.width,
    height: region.height * rect.height,
  };
}

/**
 * The letterbox-corrected content rect for `object-fit: contain` media, in
 * pixels relative to the container's own origin (before any zoom/pan). Given a
 * container size and the media's natural size, returns the centred rectangle
 * the media actually occupies — excluding the letterbox/pillarbox bars.
 *
 * Pure so the letterbox math is unit-testable without a DOM.
 */
export function containRect(
  containerWidth: number,
  containerHeight: number,
  naturalWidth: number,
  naturalHeight: number
): { left: number; top: number; width: number; height: number } {
  if (naturalWidth <= 0 || naturalHeight <= 0 || containerWidth <= 0 || containerHeight <= 0) {
    return { left: 0, top: 0, width: containerWidth, height: containerHeight };
  }
  const containerAspect = containerWidth / containerHeight;
  const mediaAspect = naturalWidth / naturalHeight;
  let width: number;
  let height: number;
  if (mediaAspect > containerAspect) {
    // Media is wider → constrained by width, letterbox top/bottom.
    width = containerWidth;
    height = containerWidth / mediaAspect;
  } else {
    // Media is taller → constrained by height, pillarbox left/right.
    height = containerHeight;
    width = containerHeight * mediaAspect;
  }
  return {
    left: (containerWidth - width) / 2,
    top: (containerHeight - height) / 2,
    width,
    height,
  };
}

/**
 * Build a normalised region from two viewport-pixel corner points (gesture end).
 * Normalises ordering so width/height are always positive, and clamps to 0–1.
 */
export function regionFromPixels(rect: ContentRect, start: PixelPoint, end: PixelPoint): RegionBox {
  const a = toNormalized(rect, start);
  const b = toNormalized(rect, end);
  const x = Math.min(a.x, b.x);
  const y = Math.min(a.y, b.y);
  const width = Math.abs(a.x - b.x);
  const height = Math.abs(a.y - b.y);
  return { x, y, width, height };
}
