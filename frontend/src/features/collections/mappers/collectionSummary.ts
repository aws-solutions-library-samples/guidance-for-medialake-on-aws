/**
 * Collection -> CollectionSummary.
 *
 * The single place that reads wire fields for display. Capabilities mirror the backend's
 * access rule (`auth/custom_authorizer/collection_access.py`): contributor adds and removes
 * items, editor edits and manages rules, admin manages grants, and delete is never derived
 * from a grant (`myPermission.canDelete`).
 */

import type { AccessLevel, Collection, CollectionSummary } from '../types';

const LEVEL_RANK: Record<AccessLevel, number> = {
  viewer: 1,
  contributor: 2,
  editor: 3,
  admin: 4,
  owner: 5,
};

/** True when `level` is at least `minimum`. */
export function hasLevel(level: AccessLevel | null | undefined, minimum: AccessLevel): boolean {
  return level != null && LEVEL_RANK[level] >= LEVEL_RANK[minimum];
}

export interface SummaryOptions {
  /** The favorites list carries the flag; other lists do not, so the caller can supply it. */
  isFavorite?: boolean;
}

export function toCollectionSummary(
  collection: Collection,
  options: SummaryOptions = {}
): CollectionSummary {
  const { myPermission, counts } = collection;
  const level = myPermission.level;
  return {
    id: collection.id,
    name: collection.name,
    description: collection.description,
    typeId: collection.typeId,
    blockMajor: collection.blockMajor,
    parentId: collection.parentId,
    path: collection.path,
    owner: collection.owner,
    version: collection.version,
    status: collection.status,
    itemCount: counts.itemCount,
    subCollectionCount: counts.subCollectionCount,
    subtreeItemCount: counts.subtreeItemCount,
    isShared: collection.shareCount > 0,
    shareCount: collection.shareCount,
    isFavorite: options.isFavorite ?? collection.favorite ?? false,
    inherit: collection.inherit,
    cover: collection.cover,
    metadata: collection.metadata,
    createdAt: collection.createdAt,
    updatedAt: collection.updatedAt,
    myLevel: level,
    accessInherited: myPermission.inherited,
    canContribute: hasLevel(level, 'contributor'),
    canEdit: hasLevel(level, 'editor'),
    canShare: hasLevel(level, 'admin'),
    canDelete: myPermission.canDelete,
    deletedHere: Boolean(collection.deletedAt),
  };
}

export function toCollectionSummaries(
  collections: readonly Collection[],
  options: SummaryOptions = {}
): CollectionSummary[] {
  return collections.map((collection) => toCollectionSummary(collection, options));
}

export interface CardDisplayFacts {
  ownerName?: string;
  coverImage?: string;
}

/**
 * The card and widget adapter: a summary plus the display facts the row does not carry.
 * Cards, the list showcase and the dashboard widgets all build their data here, so a field
 * change in `Collection` surfaces as one compile error in `toCollectionSummary`.
 */
export function toCollectionCardData(
  collection: Collection,
  facts: CardDisplayFacts & SummaryOptions = {}
): CollectionSummary & CardDisplayFacts {
  const { ownerName, coverImage, ...options } = facts;
  return { ...toCollectionSummary(collection, options), ownerName, coverImage };
}
