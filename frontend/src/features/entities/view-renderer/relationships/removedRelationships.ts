/**
 * Links the reader has just removed, so they leave the page at once.
 *
 * ## Why a refetch is not enough
 *
 * Removing a link is a write to the graph. The rows a section shows come from the read
 * plane, a search projection that catches up a few seconds later. So the refetch that
 * follows a successful removal still returns the removed row, and the reader saw a
 * success message next to a row that had not gone anywhere (observed on a test
 * deployment: still listed five seconds on). They could press Remove again and get an
 * error for a link that no longer exists.
 *
 * ## What this does instead
 *
 * The id of a removed link is remembered here, and `useRelationshipSection` leaves any
 * row with that id out of what it returns and takes it off the section's count. The
 * read plane is still asked again, straight away and once more after
 * {@link SETTLE_REFETCH_MS}, so counts elsewhere on the page converge without the reader
 * doing anything.
 *
 * ## Why a module store and not the query cache
 *
 * Editing cached pages would have to find every cached page of every section, in both
 * directions and at both the preview and the expanded size, and a refetch arriving a
 * moment later would put the row straight back. A set of ids is checked wherever rows are
 * read and survives any number of refetches.
 *
 * Ids are never reused, so an entry is harmless once the projection has caught up. They
 * are kept for the life of the tab and bounded by {@link MAX_REMEMBERED}.
 */

import { useSyncExternalStore } from 'react';

/** How long after a removal the page asks the read plane once more. */
export const SETTLE_REFETCH_MS = 4000;

/** Oldest ids are dropped past this many; a reader does not unlink this often in a tab. */
export const MAX_REMEMBERED = 500;

let removed: ReadonlySet<string> = new Set<string>();
const listeners = new Set<() => void>();

/** Remember that this link was removed. Rows carrying its id are no longer shown. */
export function markRelationshipRemoved(relationshipId: string): void {
  if (!relationshipId || removed.has(relationshipId)) return;
  const next = [...removed, relationshipId];
  removed = new Set(next.slice(Math.max(0, next.length - MAX_REMEMBERED)));
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const snapshot = (): ReadonlySet<string> => removed;

/** The ids removed in this tab. Stable until the next removal. */
export function useRemovedRelationshipIds(): ReadonlySet<string> {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

/**
 * The rows still linked, and the total to show for them.
 *
 * `total` is the server's count less the removed rows that are still in this page of its
 * answer. Once the projection has caught up the server's own count is right and nothing
 * is subtracted, so the number is never taken off twice.
 */
export function withoutRemoved<Row extends { relationshipId: string }>(
  rows: readonly Row[],
  total: number,
  removedIds: ReadonlySet<string>
): { rows: Row[]; total: number } {
  if (removedIds.size === 0) return { rows: rows as Row[], total };
  const kept = rows.filter((row) => !removedIds.has(row.relationshipId));
  return { rows: kept, total: Math.max(0, total - (rows.length - kept.length)) };
}

/** Test seam: forget every removal. */
export function resetRemovedRelationships(): void {
  removed = new Set<string>();
  listeners.forEach((listener) => listener());
}
