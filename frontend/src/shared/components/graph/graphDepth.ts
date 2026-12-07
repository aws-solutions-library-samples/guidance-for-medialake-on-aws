/**
 * The depth control's vocabulary.
 *
 * Depth is the reader's one lever over how much the server walks, so it is also the
 * cost control: a surface reads two hops by default and the reader chooses to pay
 * for three to five. That default is the reason this is a bounded set of named cells
 * rather than a free number input — an unbounded depth on a dense graph is a request
 * nobody meant to make.
 *
 * Pure, and separate from the components, so both halves are testable without a
 * render and so the component files export only components
 * (`react-refresh/only-export-components`).
 */

/** The depth ceiling, mirrored here so a malformed config cannot exceed it. */
export const MAX_DEPTH = 5;

/** The depth to read when a caller names none. Two hops: neighbours and theirs. */
export const DEFAULT_DEPTH = 2;

/** A configured default depth, bounded into 1..{@link MAX_DEPTH}. */
export function clampDepth(value: number | undefined): number {
  if (value === undefined || !Number.isInteger(value)) return DEFAULT_DEPTH;
  return Math.min(Math.max(value, 1), MAX_DEPTH);
}

/**
 * The depth cells to render, from a config's `allowedDepths`.
 *
 * An absent or empty list falls back to the default ALONE rather than to 1..5 —
 * offering a depth the configuration did not allow would make the surface the
 * authority on a constraint its definition owns.
 */
export function allowedDepthCells(
  config: { defaultDepth?: number; allowedDepths?: number[] } | null | undefined
): number[] {
  const allowed = Array.isArray(config?.allowedDepths) ? config.allowedDepths : [];
  const cells = [
    ...new Set(allowed.filter((d) => Number.isInteger(d) && d >= 1 && d <= MAX_DEPTH)),
  ];
  return cells.length > 0 ? cells.sort((a, b) => a - b) : [clampDepth(config?.defaultDepth)];
}

/**
 * Every depth the reader may choose, for a surface with no configured subset.
 *
 * The inline panel on a detail page has no view definition behind it, so it offers
 * the full range: it opens at {@link DEFAULT_DEPTH} and the reader takes it further.
 */
export function fullDepthRange(): number[] {
  return Array.from({ length: MAX_DEPTH }, (_, index) => index + 1);
}
