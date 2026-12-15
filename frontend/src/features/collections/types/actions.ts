/** Type action wire types (`collections/{id}/actions/{actionId}/run`). */

export interface RunActionInput {
  /** Ref keys of the selected items, for an item or bulk action. */
  itemRefs?: string[];
}

/** The execution to follow; a bulk selection returns a run group instead. */
export interface RunActionResult {
  executionId?: string;
  runGroupId?: string;
}
