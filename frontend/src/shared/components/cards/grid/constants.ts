/**
 * Virtual grid constants — single source for layout math inputs.
 */

import type { AspectRatio, CardSize } from '../types';

/** Minimum card widths (px) per size — full cards. Matches the pre-redesign breakpoints. */
export const MIN_COLUMN_WIDTHS: Record<CardSize, number> = {
  small: 180,
  medium: 240,
  large: 320,
};

/**
 * Minimum card widths (px) per size — compact cards.
 *
 * The floor is set by the Omakase chroming, not by the design: video/audio
 * cards mount a `media-controller` whose own shadow-DOM stylesheet holds it at
 * a 160px minimum. Card media boxes are `overflow-hidden`, so anything below
 * that clipped the controls pinned to the player's right edge — the mute button
 * and the time readout (measured at 143px wide: a 160px player, 17px clipped).
 * We cannot reach into the shadow DOM to relax it, so the box has to fit it.
 */
export const COMPACT_MIN_WIDTHS: Record<CardSize, number> = {
  small: 176,
  medium: 208,
  large: 240,
};

/** Gap between cards / rows (px). */
export const GRID_GAP = 16;

/** Hard cap on columns regardless of container width. */
export const MAX_COLUMNS = 8;

/** Fixed row heights (px) per size for the horizontal list view. */
export const LIST_ROW_HEIGHTS: Record<CardSize, number> = {
  small: 96,
  medium: 112,
  large: 136,
};

/** Load the next page when within this many rows of the end. */
export const LOAD_MORE_THRESHOLD = 2;

/** Per-card entry-animation stagger (ms) — reading order across a batch. */
export const STAGGER_MS = 40;

/** Cap on stagger steps: cards beyond this appear with the last group. */
export const STAGGER_MAX_STEPS = 10;

/** Virtualizer overscan (rows above/below the viewport). */
export const OVERSCAN = 3;

/** Media height divisors: height = width / ratio. */
export const ASPECT_RATIO_VALUES: Record<AspectRatio, number> = {
  portrait: 3 / 4,
  square: 1,
  landscape: 16 / 9,
};

/** Estimated non-media card chrome (px). */
export const METADATA_ROW_ESTIMATE = 20;
export const METADATA_PADDING_ESTIMATE = 24;
export const TITLE_ESTIMATE = 22;
export const ACTION_BAR_ESTIMATE = 40;
export const PROGRESS_BAR_ESTIMATE = 4;
