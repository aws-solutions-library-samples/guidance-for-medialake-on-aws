/** Collections realtime message types. Frames are invalidation-grade: they carry no data. */

/** Messages on `collections:collection:{id}`. */
export const COLLECTION_MESSAGE_TYPES = [
  'collections.membership_changed',
  'collections.order_changed',
  'collections.rule_state_changed',
] as const;
export type CollectionMessageType = (typeof COLLECTION_MESSAGE_TYPES)[number];

/** Messages on `collections:tenant:{tenantId}`: the single refresh hint. */
export const COLLECTION_TENANT_MESSAGE_TYPES = ['collections.refresh'] as const;
