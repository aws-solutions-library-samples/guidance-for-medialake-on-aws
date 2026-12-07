/**
 * Toast queue — the single React Aria ToastQueue instance for the app.
 *
 * React Aria owns ordering, timeout/pause-on-hover semantics, the max-visible
 * cap, and screen-reader announcement (via ToastRegion). We layer on top:
 *  - a stable id → queue-key map, so the shared API can address a toast by a
 *    caller-supplied `id` for dismiss/update/replace (loading → success) flows,
 *    since RAC generates its own internal keys;
 *  - a bound on the total backlog (MAX_QUEUED). RAC's queue is unbounded and
 *    promotes the next waiting toast whenever one closes, so without a bound a
 *    burst of hundreds can never be cleared by hand;
 *  - a dismiss-all that empties the backlog, not only the visible toasts.
 */

import { UNSTABLE_ToastQueue as ToastQueue } from 'react-aria-components';
import { MAX_QUEUED, MAX_VISIBLE, VIEW_TRANSITION_MIN_INTERVAL_MS } from './policy';
import type { ToastContent } from './types';

/** When the previous queue update ran (ms since epoch); drives burst detection. */
let lastUpdateAt = Number.NEGATIVE_INFINITY;

/** The app-wide toast queue. Mounted by <Toaster/> via a ToastRegion. */
export const toastQueue = new ToastQueue<ToastContent>({
  maxVisibleToasts: MAX_VISIBLE,
  // Animate updates in a view transition when the browser supports it. Updates
  // arriving in a burst skip it: each transition snapshots the page, and one per
  // message only restarts the animation. (`::view-transition` has
  // `pointer-events: none` in index.css, so a running transition never swallows
  // clicks.)
  wrapUpdate(fn) {
    const now = Date.now();
    const inBurst = now - lastUpdateAt < VIEW_TRANSITION_MIN_INTERVAL_MS;
    lastUpdateAt = now;
    if (!inBurst && typeof document !== 'undefined' && 'startViewTransition' in document) {
      (
        document as unknown as { startViewTransition: (cb: () => void) => void }
      ).startViewTransition(fn);
    } else {
      fn();
    }
  },
});

/** Maps a caller-supplied stable id → the RAC queue key currently backing it. */
const idToKey = new Map<string | number, string>();

/**
 * Every toast in the queue, newest first (the order RAC keeps: `add` unshifts).
 * Index < MAX_VISIBLE is on screen; the rest are waiting.
 */
const held: Array<{ key: string; persistent: boolean }> = [];

/** Total toasts in the queue, visible plus waiting. */
export function getQueuedCount(): number {
  return held.length;
}

const heldListeners = new Set<() => void>();

/**
 * Subscribe to changes in the held count. React Aria notifies its own
 * subscribers inside `add()`, before this module records the new toast, so a
 * snapshot read there would be stale; these listeners fire after the count is
 * updated.
 */
export function subscribeQueuedCount(fn: () => void): () => void {
  heldListeners.add(fn);
  return () => heldListeners.delete(fn);
}

function notifyHeld(): void {
  for (const fn of heldListeners) fn();
}

/**
 * Drop waiting toasts until the queue fits MAX_QUEUED. Visible toasts are never
 * dropped (that would move what the user is looking at). Among waiting toasts,
 * the oldest auto-dismissing one goes first, then the oldest persistent one.
 */
function evictOverflow(): void {
  while (held.length > MAX_QUEUED) {
    const waiting = held.slice(MAX_VISIBLE);
    const victim = [...waiting].reverse().find((t) => !t.persistent) ?? waiting[waiting.length - 1];
    if (!victim) return;
    toastQueue.close(victim.key);
  }
}

/** Add a toast, remembering the id→key mapping when an id is provided. */
export function enqueue(
  content: ToastContent,
  options: { timeout?: number; onClose?: () => void }
): string {
  // If an id is reused, close the prior instance first (update/replace).
  if (content.id != null) {
    const existing = idToKey.get(content.id);
    if (existing) toastQueue.close(existing);
  }
  // RAC ignores timeout when not finite → persistent, which is what we want
  // for error/loading.
  const timeout = options.timeout && Number.isFinite(options.timeout) ? options.timeout : undefined;
  const key: string = toastQueue.add(content, {
    timeout,
    onClose: () => {
      const index = held.findIndex((t) => t.key === key);
      if (index >= 0) {
        held.splice(index, 1);
        notifyHeld();
      }
      // Only forget the id if it still points at this toast (not a replacement).
      if (content.id != null && idToKey.get(content.id) === key) idToKey.delete(content.id);
      options.onClose?.();
    },
  });
  held.unshift({ key, persistent: timeout === undefined });
  if (content.id != null) idToKey.set(content.id, key);
  evictOverflow();
  notifyHeld();
  return content.id != null ? String(content.id) : key;
}

/** Close a toast by caller id or raw queue key; close all (visible and waiting) when omitted. */
export function dequeue(id?: string | number): void {
  if (id == null) {
    // Close the visible toasts AND the waiting backlog; closing only the visible
    // ones would promote the backlog straight into the freed slots.
    for (const { key } of [...held]) toastQueue.close(key);
    idToKey.clear();
    return;
  }
  const key = idToKey.get(id) ?? String(id);
  toastQueue.close(key);
  idToKey.delete(id);
}
