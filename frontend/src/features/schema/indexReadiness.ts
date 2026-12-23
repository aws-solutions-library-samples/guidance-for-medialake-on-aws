/**
 * Joins the Schema service's flagged paths with the indexes service's reconcile record.
 *
 * The schema route says which fields a block puts in the index mapping and at which
 * `revision`. The indexes route says what the reconciler recorded for the block's namespace:
 * a state per path it applied or tried to apply, and the revision its last run read. A path
 * the record does not list was either never reconciled or already mapped, and the revisions
 * tell the two apart: a run that read this block's revision or a later one has seen the path.
 */

import type { BlockIndexState, ContentPathReadiness, FieldIndexState } from './types';

/** How often the screen re-reads the record while a field is pending. */
export const PENDING_REFETCH_MS = 5000;

/** The state of each flagged path (`namespace.name`), or `undefined` when the record is unread. */
export function fieldIndexStates(
  block: Pick<BlockIndexState, 'namespace' | 'revision' | 'flaggedPaths'>,
  readiness: ContentPathReadiness | undefined
): Record<string, FieldIndexState> | undefined {
  if (!readiness) return undefined;
  const reconciled = readiness.revision !== null && readiness.revision >= block.revision;
  const out: Record<string, FieldIndexState> = {};
  for (const path of Object.keys(block.flaggedPaths)) {
    const name = path.slice(block.namespace.length + 1);
    const own = Object.entries(readiness.paths).filter(
      ([key]) => key === name || key.startsWith(`${name}.`)
    );
    const failed = own.find(([, entry]) => entry.state === 'failed');
    if (failed) {
      out[path] = { state: 'failed', reason: failed[1].reason };
    } else if (own.some(([, entry]) => entry.state === 'pending')) {
      out[path] = { state: 'pending' };
    } else if (own.length > 0 || reconciled) {
      out[path] = { state: 'applied' };
    } else {
      out[path] = { state: 'pending' };
    }
  }
  return out;
}

/** Whether any field is still waiting, which is what keeps the screen refreshing. */
export function anyPending(states: Record<string, FieldIndexState> | undefined): boolean {
  return Object.values(states ?? {}).some((entry) => entry.state === 'pending');
}
