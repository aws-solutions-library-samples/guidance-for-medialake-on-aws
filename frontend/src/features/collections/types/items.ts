/** Collection item wire types (`collections/{id}/items`). */

import type { Ref } from '@/shared/types/ref';

export type ItemKind = 'asset' | 'asset_segment' | 'entity';

/** Maximum entries per add or remove call. */
export const MAX_ITEMS_PER_CALL = 250;

/** One reason an item is in the collection: `manual` or `rule:{ruleId}`. Keys are data. */
export interface Inclusion {
  ruleVersion?: number;
  seq?: number;
  addedAt?: string;
  addedBy?: string;
}

/** An item as the paged list shows it (the items-index document). */
export interface CollectionItemListEntry {
  collectionId: string;
  kind: ItemKind;
  /** Canonical key, e.g. `ASSET#id`. It contains `#`, so a path must percent-encode it. */
  refKey: string;
  /** The owning asset or entity id; a segment's refId is its asset. */
  refId: string;
  /**
   * The full reference (`{kind, assetId, extent}` or `{kind, entityId}`). The documented list
   * shape carries it; the list does not return it yet, and `detail/itemRef.ts` reads it from
   * `refKey` until it does.
   */
  ref?: Ref;
  orderKey: string;
  inclusions: Record<string, Inclusion>;
  /** Removed by hand while a rule still matches it. Listed only by the excluded route. */
  excluded: boolean;
  itemVersion: number;
}

/** An item row as a write returns it. */
export interface CollectionItem {
  collectionId: string;
  kind: ItemKind;
  refKey: string;
  ref: Ref;
  inclusions: Record<string, Inclusion>;
  excluded: boolean;
  present: boolean;
  orderKey: string;
  itemVersion: number;
  annotations: Record<string, unknown>;
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  updatedBy: string;
}

export type ItemWriteStatus = 'added' | 'removed' | 'skipped' | 'failed' | 'unchanged';
export type ItemTransition = 'added' | 'removed' | 'none';

export interface ItemWriteResult {
  refKey: string | null;
  status: ItemWriteStatus;
  transition: ItemTransition;
  itemVersion?: number;
  item?: CollectionItem;
  error?: { code: string; message: string };
}

export interface ItemsWriteSummary {
  added: number;
  removed: number;
  skipped: number;
  failed: number;
}

/** Body of a bulk add or remove: one result per entry, plus the rows that changed. */
export interface BulkItemsResponse {
  results: ItemWriteResult[];
  items: CollectionItem[];
  summary: ItemsWriteSummary;
}

/** Body of a single-item command (move, restore). */
export interface SingleItemResponse {
  results: ItemWriteResult[];
  items: CollectionItem[];
}

export interface AddItemsInput {
  /** At most 250. Each entry is added, skipped or failed on its own. */
  items: Ref[];
}

export interface RemoveItemsInput {
  /** At most 250 ref keys. A rule-fed item becomes excluded and can be restored. */
  refKeys: string[];
}

/** Reorder between two neighbours, or replace a segment's range. Exactly one kind. */
export type MoveItemInput = { after?: string | null; before?: string | null } | { ref: Ref };
