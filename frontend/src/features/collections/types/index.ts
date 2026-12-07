/**
 * Collections Feature - Type Definitions
 */

import type { BaseEntity } from '@/shared/api/types';

/**
 * One stored piece of cover art, as the API returns it.
 *
 * `mediaPath` is unsigned and same-origin — authorization comes from the tenant
 * media cookie, so it goes straight into `<img src>`. `attribution` is present
 * only for externally sourced images, and when it is, the credit MUST be
 * displayed: the API refuses to store art whose licence requires credit unless
 * the credit fields are complete.
 */
export interface CollectionCoverArt {
  mediaPath: string;
  objectKey: string;
  contentType: string;
  width: number;
  height: number;
  /** The slot's shape, e.g. `"2:3"`. Echoed by the server, not computed here. */
  aspect: string;
  origin: 'human' | 'pipeline';
  createdBy?: string;
  sourceAssetId?: string;
  crop?: { x: number; y: number; width: number; height: number };
  attribution?: {
    creatorName?: string;
    creatorUrl?: string;
    creditLine?: string;
    licenseCode?: string;
    licenseUrl?: string;
    sourcePageUrl?: string;
    attributionRequired?: boolean;
    modifications?: string[];
  };
}

/**
 * Collection entity representing a group of assets
 */
export interface Collection extends BaseEntity {
  collectionId: string;
  name: string;
  description?: string;
  /**
   * Curated cover art, keyed by slot (`poster` is the only slot v1 writes).
   *
   * A stored image in the managed Display bucket, NOT an asset reference: the
   * value is an unsigned `/media/display/*` path an `<img>` can use directly.
   * The old `coverImageAssetId` needed a second fetch to resolve a presigned
   * thumbnail, which expired and vanished when the asset left the collection.
   */
  coverArt?: Record<string, CollectionCoverArt>;
  assetCount: number;
  /**
   * Recursive count including sub-collections. Optional: the subtree rollup is
   * not computed yet, so consumers should fall back to `assetCount`.
   */
  totalAssetCount?: number;
  subCollectionCount: number;
  /** True when the collection has any user/team shares. */
  isShared: boolean;
  /** How many principals it is shared with (the ACL itself is at /members). */
  shareCount?: number;
  /** Per-user favorite flag, resolved for the calling user. */
  isFavorite: boolean;
  /** private = owner only; team = team-owned; shared = shared with specific users/teams. */
  shareScope?: 'private' | 'team' | 'shared';
  sharedBy?: string;
  tags?: string[];
  /** User owner (mutually exclusive with ownerTeamId). */
  owner?: CollectionOwner;
  /** Set when the collection is user-owned. */
  ownerId?: string;
  /** Team owner (mutually exclusive with ownerId). */
  ownerTeamId?: string;
  collectionTypeId?: string;
  parentCollectionId?: string;
  ancestorIds?: string[];
  membershipType?: 'manual' | 'dynamic' | 'hybrid';
  /** The caller's effective permission, for UI affordances. */
  myPermission?: 'owner' | 'admin' | 'editor' | 'contributor' | 'viewer' | 'none';
  status?: 'active' | 'deleted';
  lastActivityAt?: string;
  permissions?: {
    canEdit: boolean;
    canDelete: boolean;
    canShare: boolean;
  };
  color?: string;
  /** Free-form key/value metadata. */
  metadata?: Record<string, string>;
}

/**
 * Collection owner information
 */
export interface CollectionOwner {
  id: string;
  name: string;
  avatar?: string;
}

/**
 * Parameters for creating a new collection
 */
export interface CreateCollectionParams {
  name: string;
  description?: string;
  parentCollectionId?: string;
  collectionTypeId?: string;
  membershipType?: 'manual' | 'dynamic' | 'hybrid';
  /** Assign a team as owner; omit for user-owned. */
  ownerTeamId?: string;
}

/**
 * Parameters for updating a collection
 */
export interface UpdateCollectionParams {
  /**
   * NOTE: no `id` here. The collection id is the PATH parameter — the update hook
   * takes it as `{ id, data }` and sends only `data` as the body. Including it
   * here put it in the body too, and the API forbids extra fields, so every
   * update failed with `400 id: Extra inputs are not permitted`.
   */
  name?: string;
  description?: string;
  /**
   * Cover art is NOT settable here — it is image bytes, not a field. See
   * `useSetCollectionCoverArt`. The API rejects `coverImageAssetId` outright.
   */
  /** Accent colour, used when there is no cover art. */
  color?: string | null;
  tags?: string[];
  /** Free-form key/value metadata. Values are strings on the wire. */
  metadata?: Record<string, string>;
}

/**
 * Collection sort options
 */
export type CollectionSortField = 'name' | 'createdAt' | 'updatedAt' | 'assetCount';
export type CollectionSortOrder = 'asc' | 'desc';

/**
 * Collection filter options (includes sort for API calls)
 */
/**
 * List filters.
 *
 * Every field here is one the LIST ROUTE actually reads
 * (`backend/src/collections/api/routes/manage_collections.py`). That matters more
 * than it sounds: an unrecognised query parameter is silently ignored rather than
 * rejected, so offering a filter the API does not implement produces a control that
 * appears to work and changes nothing.
 *
 * Deliberately absent for that reason: `membershipType`, tags, and
 * updated-within-a-window. The first is stored per collection but is not a list
 * filter; the other two have no server-side support at all. Filtering the current
 * page client-side would be worse than not offering them — it would silently filter
 * only the rows that happen to be loaded.
 */
export interface CollectionFilters {
  search?: string;
  isShared?: boolean;
  ownerId?: string;
  teamId?: string;
  collectionTypeId?: string;
  /** How the collection came to exist. */
  creationSource?: 'manual' | 'pipeline' | 'agent' | 'template';
  pipelineId?: string;
  parentCollectionId?: string;
  rootOnly?: boolean;
  sortBy?: CollectionSortField;
  sortOrder?: CollectionSortOrder;
}

export interface CollectionSort {
  field: CollectionSortField;
  order: CollectionSortOrder;
}

/**
 * Collections store state
 */
export interface CollectionsState {
  selectedCollectionId: string | null;
  filters: CollectionFilters;
  sort: CollectionSort;
}

/**
 * Collections store actions
 */
export interface CollectionsActions {
  setSelectedCollection: (id: string | null) => void;
  setFilters: (filters: Partial<CollectionFilters>) => void;
  setSort: (sort: CollectionSort) => void;
  resetFilters: () => void;
}
