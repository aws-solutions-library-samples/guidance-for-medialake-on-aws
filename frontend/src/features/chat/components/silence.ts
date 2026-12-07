/** Silence thresholds for a running answer. */
export const STILL_WORKING_MS = 15_000;
export const STALLED_MS = 60_000;

export type SilenceState = 'none' | 'still-working' | 'stalled';

/** Pure: which silence state applies after `silentMs` of a running answer. */
export function silenceState(running: boolean, silentMs: number): SilenceState {
  if (!running) return 'none';
  if (silentMs >= STALLED_MS) return 'stalled';
  if (silentMs >= STILL_WORKING_MS) return 'still-working';
  return 'none';
}
