/**
 * `CollectionSummary`: the one view model of a collection that cards, dashboard widgets,
 * the card actions and the dialogs consume. It is produced from a `Collection` by
 * `toCollectionSummary`, and is the only shape those consumers know, so a change to the wire
 * type fails to compile in the mapper and nowhere else.
 */

import type { AccessLevel, CollectionCover, CollectionOwner, CollectionStatus } from './collection';

export interface CollectionSummary {
  id: string;
  name: string;
  description: string;
  typeId: string;
  /** The block major the metadata was written with; null for a type with no block. */
  blockMajor: number | null;
  parentId: string | null;
  /** Ancestor ids, root first; a descendant carries this collection's id in its path. */
  path: string[];
  owner: CollectionOwner;
  /** The concurrency token an update, move or transfer must send back. */
  version: number;
  status: CollectionStatus;
  itemCount: number;
  subCollectionCount: number;
  /** Items in this collection and every descendant. */
  subtreeItemCount: number;
  /** True when anyone besides the owner holds a grant. */
  isShared: boolean;
  shareCount: number;
  isFavorite: boolean;
  /** Whether grants stop at this collection. */
  inherit: boolean;
  cover: CollectionCover;
  metadata: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
  /** The caller's level, and what it allows. Derived once, here. */
  myLevel: AccessLevel;
  accessInherited: boolean;
  canContribute: boolean;
  canEdit: boolean;
  canShare: boolean;
  canDelete: boolean;
  /** This collection is itself the deleted root (not only under one), so it can be recovered. */
  deletedHere?: boolean;
}
