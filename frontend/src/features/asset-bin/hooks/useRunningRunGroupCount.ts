/**
 * useRunningRunGroupCount — how many of the user's run groups still have work in
 * flight, for the Activity tab's count beside the running downloads.
 *
 * Counted from the server's run list (`useRunGroupList`), which says per group whether
 * its batch is still `open`: no per-group detail fetch. The list polls while any group
 * on its first page is open, so the count falls on its own as batches settle.
 */
import type { RunGroupListItem } from '../types';

export function useRunningRunGroupCount(runGroups: RunGroupListItem[]): number {
  return runGroups.filter((group) => group.batchState === 'open').length;
}
