/**
 * Playback span — "start at the in point, stop at the out point", for a player showing a
 * slice of a longer file (an interview inside a programme, a scene inside a reel).
 *
 * Pure: the caller feeds it the player's events and applies what it returns, so the rule
 * is testable without a player and any surface can reuse it with any player.
 *
 * The rule:
 *
 * - On ready the player is cued to the span's start.
 * - Playback that STARTS inside the span stops at its end (paused, parked on the end).
 * - Playback started outside the span is the viewer's choice and is never stopped: a
 *   seek out of the span and play runs on.
 * - Play again while parked on the end restarts the span from its start, like a clip.
 * - A seek while playing re-decides from where it lands: into the span re-arms the stop,
 *   out of it disarms it.
 */

export interface PlaybackSpan {
  /** In point, seconds. */
  start: number;
  /** Out point, seconds, after `start`; `null` runs to the end of the file. */
  end: number | null;
}

/**
 * A span from raw times, or `null` when there is nothing to enforce (no start and no
 * end). A non-finite or negative start counts as 0; an end at or before the start is
 * dropped, leaving a span that runs to the end of the file.
 */
export function playbackSpan(
  start: number | null | undefined,
  end: number | null | undefined
): PlaybackSpan | null {
  const from = typeof start === 'number' && Number.isFinite(start) && start > 0 ? start : 0;
  const to = typeof end === 'number' && Number.isFinite(end) && end > from ? end : null;
  if (from === 0 && to === null) return null;
  return { start: from, end: to };
}

/** What the caller must do to the player. Empty means nothing. */
export interface SpanAction {
  seek?: number;
  pause?: boolean;
}

/**
 * Slack for comparing player times, seconds. A frame at 24 fps is ~0.042 s; a seek to the
 * span end can land a hair before it.
 */
export const SPAN_EPSILON = 0.05;

export interface SpanGuard {
  /** The player is ready: cue it. */
  onReady(currentTime: number): SpanAction;
  /** Playback started at `currentTime`. */
  onPlay(currentTime: number): SpanAction;
  /** A progress tick while playing. */
  onProgress(currentTime: number): SpanAction;
  /** A seek landed at `currentTime`. */
  onSeeked(currentTime: number, playing: boolean): SpanAction;
}

export function createSpanGuard(span: PlaybackSpan): SpanGuard {
  // Whether the current run of playback should stop at the end.
  let armed = false;
  // Paused on the end by the guard itself (not by the viewer seeking there).
  let parked = false;
  const inside = (t: number) =>
    t >= span.start - SPAN_EPSILON && (span.end === null || t < span.end - SPAN_EPSILON);
  const atEnd = (t: number) => span.end !== null && Math.abs(t - span.end) <= SPAN_EPSILON;

  return {
    onReady(currentTime) {
      armed = false;
      parked = false;
      return Math.abs(currentTime - span.start) > SPAN_EPSILON ? { seek: span.start } : {};
    },
    onPlay(currentTime) {
      if (parked && atEnd(currentTime)) {
        parked = false;
        armed = true;
        return { seek: span.start };
      }
      parked = false;
      armed = inside(currentTime);
      return {};
    },
    onProgress(currentTime) {
      if (!armed || span.end === null || currentTime < span.end - SPAN_EPSILON) return {};
      armed = false;
      parked = true;
      return { pause: true, seek: span.end };
    },
    onSeeked(currentTime, playing) {
      // The guard's own park-on-end seek reports back here; it must not clear `parked`.
      if (parked && atEnd(currentTime)) return {};
      parked = false;
      if (playing) armed = inside(currentTime);
      return {};
    },
  };
}
