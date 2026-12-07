/**
 * The agent → canvas handoff for a proposed change set.
 *
 * The interface agent proposes `apply_canvas_change_set`; the user clicks Apply in
 * the chat panel, which may be on any page. The change set therefore has to
 * survive a route change to `/workflows/canvas` before anything can be built.
 *
 * **Applied AFTER navigation, deliberately.** `WorkflowCanvas` calls
 * `resetWorkflow()` on mount in create mode, so a change set applied at click time
 * — before the route changes — would be wiped by the very page it was meant to
 * populate. The canvas pulls it instead, once it has reset and the node catalog is
 * available.
 *
 * Held in a module variable rather than in the workflow store for exactly that
 * reason: `resetWorkflow()` must not be able to clear it. It is also not URL state
 * — a whole pipeline definition does not belong in a query string.
 *
 * Single-slot and consume-once: a second proposal replaces an unconsumed first
 * (the newer one is what the user just approved), and reading it removes it so a
 * later remount cannot rebuild the same nodes a second time.
 *
 * Holds the PROPOSED shape, not the store's `CanvasChangeSet`: a node spec needs
 * version, title, category and handle lists that only the node catalog knows, and
 * the catalog lives on the canvas. Resolution therefore happens on arrival, not at
 * click time (see `resolveChangeSetSpecs`).
 */
import type { ProposedChangeSet } from './normaliseChangeSet';

/** A change set awaiting a canvas to apply it, or null. */
let pending: ProposedChangeSet | null = null;

/** Hand a change set to the next canvas that mounts. */
export function setPendingCanvasChangeSet(changeSet: ProposedChangeSet): void {
  pending = changeSet;
}

/**
 * Take the pending change set, if any. Removes it — see consume-once above.
 */
export function consumePendingCanvasChangeSet(): ProposedChangeSet | null {
  const changeSet = pending;
  pending = null;
  return changeSet;
}

/** Whether a change set is waiting, without consuming it. */
export function hasPendingCanvasChangeSet(): boolean {
  return pending !== null;
}

/** Drop anything pending (used when a proposal is superseded or cancelled). */
export function clearPendingCanvasChangeSet(): void {
  pending = null;
}
