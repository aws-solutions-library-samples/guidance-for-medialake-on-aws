/**
 * Collection wire types.
 *
 * These mirror the Collections API response bodies exactly (camelCase), as built by
 * `backend/src/collections/api/presenters.py`. Screens do not read these directly for
 * display: they go through the `CollectionSummary` mapper (`../mappers/collectionSummary.ts`),
 * so a renamed or removed field fails at compile time in one place.
 */

import type { Ref } from '@/shared/types/ref';

export type OwnerKind = 'user' | 'team' | 'tenant';

/** Who owns a collection. `tenant` marks an orphaned collection. */
export interface CollectionOwner {
  kind: OwnerKind;
  id: string;
}

/** Levels a grant may carry, in ascending order. */
export const GRANT_LEVELS = ['viewer', 'contributor', 'editor', 'admin'] as const;
export type GrantLevel = (typeof GRANT_LEVELS)[number];

/** The caller's effective level on a collection. `owner` is never granted, only held. */
export type AccessLevel = GrantLevel | 'owner';

/** The caller's effective permission on one collection (`myPermission`). */
export interface MyPermission {
  level: AccessLevel;
  /** The ancestor whose grant gave this level; null for ownership, a direct grant or admin. */
  sourceId: string | null;
  /** True only when the level comes from an ancestor. */
  inherited: boolean;
  /** Owner, owning-team admin or tenant admin. Never derived from a grant. */
  canDelete: boolean;
}

export type CollectionStatus = 'active' | 'deleted';

/** Counts as of a point in time; the rollup is eventually consistent. */
export interface CollectionCounts {
  itemCount: number;
  subCollectionCount: number;
  subtreeItemCount: number;
  subtreeCollectionCount: number;
  asOf: string | null;
}

export const COVER_SLOTS = ['poster', 'banner', 'square'] as const;
export type CoverSlot = (typeof COVER_SLOTS)[number];
export type CoverSource = 'asset' | 'upload' | 'auto';

interface CoverSlotBase {
  setBy?: string;
  setAt?: string;
}

/** A reference to an asset. The image resolves through Assets, so access follows the asset. */
export interface AssetCoverSlot extends CoverSlotBase {
  source: 'asset';
  assetId: string;
  representation?: string;
}

/** An uploaded image. `imagePath` answers `{ url, expiresAt }`, a short-lived URL, after a read check. */
export interface UploadCoverSlot extends CoverSlotBase {
  source: 'upload';
  hasImage: true;
  imagePath: string;
  width: number | null;
  height: number | null;
  credit?: string;
}

/** Derived from the first items by order; the UI hydrates `refs`. */
export interface AutoCoverSlot extends CoverSlotBase {
  source: 'auto';
  refs: { refKey: string }[];
}

export type CoverSlotView = AssetCoverSlot | UploadCoverSlot | AutoCoverSlot;
export type CollectionCover = Record<CoverSlot, CoverSlotView>;

/** A collection as the API returns it. */
export interface Collection {
  id: string;
  name: string;
  description: string;
  owner: CollectionOwner;
  parentId: string | null;
  /** Ancestor ids, root first. */
  path: string[];
  pathVersion: number;
  typeId: string;
  blockMajor: number | null;
  /** Opaque to the platform; its shape is the type's block. Keys are never case-converted. */
  metadata: Record<string, unknown>;
  cover: CollectionCover;
  /** False when the collection stopped inheriting its parent's grants. */
  inherit: boolean;
  status: CollectionStatus;
  /** Optimistic-concurrency token: send it back as `expectedVersion`. */
  version: number;
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  updatedBy: string;
  shareCount: number;
  myPermission: MyPermission;
  counts: CollectionCounts;
  /** Present only for a caller who may delete, on a deleted collection. */
  deletedAt?: string;
  deletedBy?: string;
  /** Present on the favorites list only. */
  favorite?: boolean;
}

/** `sort` values the list route accepts. */
export type CollectionSort =
  'name' | '-name' | 'createdAt' | '-createdAt' | 'updatedAt' | '-updatedAt';

/** Query parameters the list route reads. An unknown parameter is ignored by the server. */
export interface CollectionFilters {
  search?: string;
  parentId?: string;
  rootOnly?: boolean;
  ownerId?: string;
  typeId?: string;
  favorite?: boolean;
  sort?: CollectionSort;
  limit?: number;
}

export interface CreateCollectionInput {
  name: string;
  description?: string;
  parentId?: string | null;
  /** Defaults to the system `default` type. */
  typeId?: string;
  metadata?: Record<string, unknown>;
  /** Defaults to the caller. */
  owner?: CollectionOwner;
}

export interface UpdateCollectionInput {
  expectedVersion: number;
  name?: string;
  description?: string;
  metadata?: Record<string, unknown>;
}

export interface MoveCollectionInput {
  /** Null moves the collection to the root. */
  parentId: string | null;
  expectedVersion: number;
}

/** `GET collections/{id}/ancestors`: readable ancestors, root first. */
export interface AncestorsResponse {
  items: Collection[];
}

/** One collection that holds an item, from the by-item lookup. */
export interface ContainingCollection {
  collectionId: string;
  name: string;
  parentId: string | null;
  typeId: string;
  myPermission: { level: AccessLevel };
  refKeys: string[];
}

export interface ByItemResponse {
  collections: ContainingCollection[];
  /** More collections qualify than were returned (at most 100). */
  truncated: boolean;
}

export interface ByItemQuery {
  kind: Extract<Ref['kind'], 'asset' | 'entity'>;
  id: string;
}

/** Result of `PUT`/`DELETE collections/{id}/favorite`. */
export interface FavoriteResult {
  id: string;
  favorite: boolean;
}
