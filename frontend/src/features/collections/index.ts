/**
 * Collections Feature - Public Exports
 *
 * The data layer is `api/` (one file per route group), `mappers/` (wire type to view
 * model), `realtime/` (channel hooks) and `types/`. Screens consume `CollectionSummary`,
 * never the wire `Collection`.
 */

export * from './api';
export * from './mappers';
export * from './realtime';
export * from './paths';
export type * from './types';
export {
  COVER_SLOTS,
  GRANT_LEVELS,
  MAX_ITEMS_PER_CALL,
  COLLECTION_MESSAGE_TYPES,
  COLLECTION_TENANT_MESSAGE_TYPES,
} from './types';

// Actions: the slot renderer and the run flow.
export * from './actions';
export { useCollectionCoverImages, useCoverImages } from './cover/useCoverImages';
export { OrphanedCollectionsList, ReassignDialog } from './admin/orphans';

// Detail screen: the contents of one collection.
export { CollectionDetailRoute } from './CollectionDetailRoute';
