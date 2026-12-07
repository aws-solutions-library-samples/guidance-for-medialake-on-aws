/**
 * Toast burst gate — decides whether a realtime notification gets its own toast
 * or is folded into one summary toast.
 *
 * Toasts are a preview. Every notification still persists to the notification
 * center (grouped there by `utils/grouping.ts`), so during a burst the user gets
 * one "N new notifications" toast pointing at the center instead of a stack that
 * refills faster than it can be closed.
 *
 * Rules (agreed thresholds):
 * - Up to BURST_THRESHOLD individual toasts within BURST_WINDOW_MS.
 * - The next arrival inside that window starts a burst: it and every later
 *   arrival only add to the summary count.
 * - The burst ends after BURST_QUIET_MS with no arrivals; the next notification
 *   after that gets its own toast again.
 * - If the user dismisses the summary during a burst, it stays dismissed until
 *   the burst ends (the count still lands in the center), so it can never pop
 *   straight back under the user's cursor.
 *
 * Pure and clock-injected so it can be tested without timers.
 */

/** Individual toasts allowed per window before a burst starts. */
export const BURST_THRESHOLD = 3;
/** Sliding window (ms) the threshold applies to. */
export const BURST_WINDOW_MS = 5_000;
/** Quiet time (ms) with no arrivals that ends a burst. */
export const BURST_QUIET_MS = 10_000;

/** What the caller should do with one arriving notification. */
export type GateDecision =
  | { kind: 'individual' }
  /** Show or refresh the summary toast with these totals. */
  | { kind: 'summary'; count: number; failed: number }
  /** In a burst whose summary the user dismissed: show nothing. */
  | { kind: 'suppressed' };

export interface ToastBurstGate {
  /** Record one arrival and decide how to display it. */
  admit: (opts: { failed: boolean }) => GateDecision;
  /** The user closed the summary toast. */
  summaryDismissed: () => void;
  /** Whether a burst is in progress at `now`. */
  inBurst: () => boolean;
  /** Forget all state (socket replaced, user signed out). */
  reset: () => void;
}

export function createToastBurstGate(now: () => number = Date.now): ToastBurstGate {
  /** Arrival times of individual toasts inside the current window. */
  let recent: number[] = [];
  let lastArrival = Number.NEGATIVE_INFINITY;
  let bursting = false;
  let count = 0;
  let failed = 0;
  let dismissed = false;

  const endBurstIfQuiet = (t: number) => {
    if (bursting && t - lastArrival >= BURST_QUIET_MS) {
      bursting = false;
      count = 0;
      failed = 0;
      dismissed = false;
      recent = [];
    }
  };

  return {
    admit({ failed: isFailure }) {
      const t = now();
      endBurstIfQuiet(t);
      lastArrival = t;

      if (!bursting) {
        recent = recent.filter((at) => t - at < BURST_WINDOW_MS);
        if (recent.length < BURST_THRESHOLD) {
          recent.push(t);
          return { kind: 'individual' };
        }
        bursting = true;
      }

      count += 1;
      if (isFailure) failed += 1;
      return dismissed ? { kind: 'suppressed' } : { kind: 'summary', count, failed };
    },
    summaryDismissed() {
      if (bursting) dismissed = true;
    },
    inBurst() {
      endBurstIfQuiet(now());
      return bursting;
    },
    reset() {
      recent = [];
      lastArrival = Number.NEGATIVE_INFINITY;
      bursting = false;
      count = 0;
      failed = 0;
      dismissed = false;
    },
  };
}
