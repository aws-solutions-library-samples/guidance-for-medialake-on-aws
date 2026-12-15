/**
 * Collection actions: the slot renderer, the hook behind it and the run status drawer.
 * See `CollectionActionSlot` for how the detail screens plug in.
 */

export { CollectionActionSlot, type CollectionActionSlotProps } from './CollectionActionSlot';
export {
  useCollectionActions,
  type ActionRunOutcome,
  type UseCollectionActionsResult,
} from './useCollectionActions';
export { ActionRunStatus, type ActionRunStatusProps } from './ActionRunStatus';
export {
  ITEM_ACTION_REQUIRES,
  holdsPermission,
  isInternalRoute,
  linkPath,
  missingPermission,
  needsSelection,
  resolveSlot,
  type ResolvedAction,
} from './actionModel';
