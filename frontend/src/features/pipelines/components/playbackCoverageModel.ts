/**
 * playbackCoverageModel — pure render-state logic for Playback coverage
 * separated from the badge component so it is
 * unit-testable and shareable without dragging React in.
 */

import type { PlaybackCoverageSummary } from '../types';

export type CoverageRenderState = 'complete' | 'partial' | 'pending' | 'unverified' | 'verifying';

/**
 * How long after a run ends the repair sweep may still upgrade its coverage.
 * Mirrors the scheduled coverage sweep's rate (repair path).
 */
export const COVERAGE_RECONCILE_WINDOW_MS = 10 * 60 * 1000;

/**
 * Normalize the reconciler's verdict + run phase into one render state.
 *
 * Coverage absent on an ACTIVE run is "pending" (recording catches up —
 * normal); absent on a TERMINAL run is "unverified" — two different truths that
 * must not collapse. Never silently "complete".
 *
 * A `partial` verdict on a run that ended MOMENTS ago is reported as
 * "verifying": the fast path verifies on the terminal event, but late-arriving
 * ownership is filled by the scheduled repair sweep, so a just-finished run
 * legitimately reads partial for a few minutes before being upgraded. Calling
 * that "Partial recording" reads as a defect the user cannot act on. Past the
 * window the verdict stands as `partial` — the sweep has had its chance, so the
 * gap is real and must not be softened forever.
 */
export function coverageRenderState(
  playback: PlaybackCoverageSummary | null | undefined,
  terminal: boolean,
  options?: { endedAt?: string | null; now?: number }
): CoverageRenderState {
  const coverage = playback?.coverage;
  if (coverage === 'complete') return 'complete';
  if (coverage === 'partial') {
    return isWithinReconcileWindow(options?.endedAt, options?.now) ? 'verifying' : 'partial';
  }
  return terminal ? 'unverified' : 'pending';
}

/** True when `endedAt` is recent enough that the repair sweep may not have run. */
function isWithinReconcileWindow(endedAt?: string | null, now?: number): boolean {
  if (!endedAt) return false;
  const ended = Date.parse(endedAt);
  if (Number.isNaN(ended)) return false;
  const elapsed = (now ?? Date.now()) - ended;
  // A future timestamp (clock skew) is treated as "just ended", not as expired.
  return elapsed < COVERAGE_RECONCILE_WINDOW_MS;
}

const TERMINAL_STATUSES = new Set(['succeeded', 'failed', 'timed_out', 'aborted', 'cached']);

/**
 * Is this run terminal for coverage purposes? Prefers the projection's own
 * `statusCategory` (present when the row came from the Playback state
 * document); falls back to the status enum for older payloads.
 */
export function isRunTerminal(run: { status?: string; statusCategory?: string }): boolean {
  if (run.statusCategory) return run.statusCategory.startsWith('terminal');
  return TERMINAL_STATUSES.has(run.status ?? '');
}
