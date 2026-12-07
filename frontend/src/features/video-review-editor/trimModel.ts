/**
 * Trim document model.
 *
 * The trim editor's single source of truth is a `TrimState`: an in/out range
 * (integer milliseconds) over a source of known `durationMs`. The timeline
 * marker is only a view of this state — every mutation flows through
 * {@link applySpan} so the range can never escape `[0, durationMs]`.
 */

export interface TrimState {
  /** Source media duration in ms — the hard bound for the trim range. */
  durationMs: number;
  /** In-point (ms), always `0 <= inMs <= durationMs`. */
  inMs: number;
  /** Out-point (ms), always `0 <= outMs <= durationMs`. */
  outMs: number;
}

/** A timeline span in milliseconds (mirrors the player port's `SpanMs`). */
export interface SpanMs {
  startMs: number;
  endMs: number;
}

/** Create a trim covering the whole source (in at 0, out at the end). */
export function createTrim(durationMs: number): TrimState {
  const bounded = Math.max(0, durationMs);
  return { durationMs: bounded, inMs: 0, outMs: bounded };
}

/** Clamp a value into `[0, max]`. */
function clamp(value: number, max: number): number {
  return Math.max(0, Math.min(value, max));
}

/**
 * Replace the trim range with a timeline span, clamped to the source bounds.
 * The span is authoritative (it comes from a completed timeline drag or a
 * Set-in/Set-out command), so both edges are taken from it rather than merged
 * with the previous range — only the source-duration bounds are enforced.
 */
export function applySpan(trim: TrimState, span: SpanMs): TrimState {
  return {
    ...trim,
    inMs: clamp(span.startMs, trim.durationMs),
    outMs: clamp(span.endMs, trim.durationMs),
  };
}
