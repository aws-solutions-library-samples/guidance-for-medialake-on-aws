/**
 * adjacentRuns — which runs sit either side of the one on screen.
 *
 * "Older" and "newer" rather than previous and next: a run list is read
 * newest-first, so "next" would be the older run to one reader and the newer one
 * to another. The words say which way each button goes.
 *
 * Pure, so the one subtle part — a neighbour that is not on the first page yet —
 * is testable without a network.
 */

/** The least a list entry must carry. */
export interface RunRef {
  executionId: string;
}

export interface AdjacentRuns<T extends RunRef> {
  /** The run started just before this one, or `undefined` when this is the oldest. */
  older?: T;
  /** The run started just after this one, or `undefined` when this is the newest. */
  newer?: T;
  /** The current run was found in the loaded pages. */
  located: boolean;
  /**
   * The oldest end of what is loaded has been reached without finding a
   * neighbour on that side, so an older run MAY exist in a page not read yet.
   */
  olderUnknown: boolean;
}

/**
 * Neighbours of `currentId` in `runs`, which must be sorted newest-first.
 *
 * `hasMore` says more pages exist beyond `runs`. Without it, "the last loaded
 * row has no older neighbour" would read as "this is the oldest run", and the
 * button would be hidden on a run that does have an older one.
 */
export function adjacentRuns<T extends RunRef>(
  runs: readonly T[],
  currentId: string,
  hasMore: boolean
): AdjacentRuns<T> {
  const index = runs.findIndex((run) => run.executionId === currentId);
  if (index < 0) return { located: false, olderUnknown: hasMore };
  const older = runs[index + 1];
  return {
    older,
    newer: index > 0 ? runs[index - 1] : undefined,
    located: true,
    olderUnknown: older === undefined && hasMore,
  };
}
