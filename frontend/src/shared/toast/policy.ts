/**
 * Toast policy — organization-wide defaults for the shared toast system.
 *
 * Central home for duration, persistence, dedupe, and viewport rules so app
 * code never hard-codes timing or severity behavior. See the Shared Toast Spec.
 */

export type ToastSeverity = 'success' | 'error' | 'warning' | 'info' | 'loading';

/**
 * Per-severity auto-dismiss durations (ms). `Infinity` = persistent (requires
 * manual dismissal). Baselines follow the spec:
 * - success: 5s (accessibility baseline, never under 5s)
 * - info:    6s (slightly longer for informative text)
 * - warning: 8s (severity + possible action)
 * - error:   persistent by default (critical errors must not vanish unnoticed)
 * - loading: persistent (resolved by promise/update/dismiss)
 */
export const DURATION: Record<ToastSeverity, number> = {
  success: 5000,
  info: 6000,
  warning: 8000,
  error: Number.POSITIVE_INFINITY,
  loading: Number.POSITIVE_INFINITY,
};

/** Severities that require a manual close affordance (persistent by default). */
export const PERSISTENT_SEVERITIES: ReadonlySet<ToastSeverity> = new Set(['error', 'loading']);

/** Max simultaneously visible toasts — prevents alert fatigue / clutter. */
export const MAX_VISIBLE = 3;

/**
 * Max toasts held at once, visible plus waiting behind the visible ones. React
 * Aria's queue is otherwise unbounded: every close promotes the next waiting
 * toast into the freed slot, so a backlog of hundreds can never be cleared by
 * hand. Past this cap the oldest waiting toast is dropped (the notification
 * center remains the durable record).
 */
export const MAX_QUEUED = 5;

/**
 * Queue updates closer together than this (ms) skip the view transition. Each
 * transition briefly snapshots the page; starting one per message during a
 * burst only restarts the animation and adds work, so bursts update in place.
 */
export const VIEW_TRANSITION_MIN_INTERVAL_MS = 300;

/**
 * Show a depleting lifetime-progress bar by default on auto-dismissing toasts,
 * so the user can see how long until it disappears (and that hovering pauses
 * it). Persistent toasts (error/loading) have no finite timeout, so no bar.
 */
export const SHOW_LIFETIME_PROGRESS_DEFAULT = true;

/** Global placement — one org-wide default for consistency. */
export const POSITION = 'top-right' as const;

/**
 * Dedupe window (ms): an identical (severity + message) toast fired again
 * within this window is suppressed to avoid spam from repeated events.
 */
export const DEDUPE_WINDOW_MS = 3000;

/**
 * Resolve the effective auto-dismiss duration for a severity, honoring an
 * explicit override and the `persistent` flag.
 */
export function resolveDuration(
  severity: ToastSeverity,
  opts?: { duration?: number; persistent?: boolean }
): number {
  if (opts?.persistent) return Number.POSITIVE_INFINITY;
  if (typeof opts?.duration === 'number') return opts.duration;
  return DURATION[severity];
}

/**
 * Whether a close (X) button should be shown for this severity/opts.
 *
 * Every toast exposes a manual-dismiss control by default (spec: "Toasts should
 * always expose a close control") — auto-dismissing toasts can still be closed
 * early. A caller can opt out with an explicit `closable: false`.
 */
export function shouldShowClose(
  _severity: ToastSeverity,
  opts?: { closable?: boolean; persistent?: boolean; duration?: number }
): boolean {
  if (typeof opts?.closable === 'boolean') return opts.closable;
  return true;
}
