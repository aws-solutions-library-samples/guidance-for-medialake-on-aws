/**
 * Asset Types
 *
 * Core types for asset data structures used across the application.
 * Re-exports and extends types from asset-detail feature.
 */

// Re-export core types from asset-detail
export type {
  Asset,
  AssetType,
  AssetStatus,
  AssetPermissions,
} from '@/features/asset-detail/types';

import type { AssetRef, AssetSegmentRef } from '@/shared/types/ref';
import type { AssetStatus } from '@/features/asset-detail/types';

/**
 * Filters for querying assets
 */
export interface AssetFilters {
  /** Filter by asset status */
  status?: AssetStatus;
  /** Filter by asset type */
  type?:
    'video' | 'audio' | 'image' | '3d' | 'pdf' | 'cad' | 'vector' | 'code' | 'archive' | 'document';
  /** Filter by owner user ID */
  ownerId?: string;
  /** Filter by collection ID */
  collectionId?: string;
  /** Search query */
  search?: string;
  /** Filter by creation date (after) */
  createdAfter?: string;
  /** Filter by creation date (before) */
  createdBefore?: string;
  /** Filter by MIME type */
  mimeType?: string;
  /** Filter by tags (assets must have all specified tags) */
  tags?: string[];
}

/**
 * Sort options for asset lists
 */
export interface AssetSort {
  /** Field to sort by */
  sortBy?: 'name' | 'createdAt' | 'updatedAt' | 'size' | 'type';
  /** Sort direction */
  sortOrder?: 'asc' | 'desc';
}

/**
 * Input for creating a new asset
 */
export interface CreateAssetInput {
  /** Asset display name */
  name: string;
  /** Asset type classification */
  type:
    'video' | 'audio' | 'image' | '3d' | 'pdf' | 'cad' | 'vector' | 'code' | 'archive' | 'document';
  /** MIME type of the asset file */
  mimeType: string;
  /** File size in bytes */
  size: number;
  /** S3 key or URL of the uploaded file */
  sourceKey: string;
  /** Optional description */
  description?: string;
  /** Optional tags */
  tags?: string[];
  /** Optional collection ID to add asset to */
  collectionId?: string;
}

/**
 * Input for updating an existing asset
 */
export interface UpdateAssetInput {
  /** Asset display name */
  name?: string;
  /** Asset description */
  description?: string;
  /** Asset tags */
  tags?: string[];
  /** Asset status */
  status?: AssetStatus;
}

/**
 * Asset version information
 */
export interface AssetVersion {
  /** Version ID */
  id: string;
  /** Version number (backend emits this as a string, e.g. "3") */
  versionNumber: string;
  /** URL to access this version */
  url: string;
  /** File size in bytes */
  size: number;
  /** ISO timestamp when version was created */
  createdAt: string;
  /** User ID who created this version */
  createdBy: string;
  /** Optional comment for this version */
  comment?: string;
  /** Whether this is the current version */
  isCurrent: boolean;
}

/**
 * Asset share link.
 *
 * Mirrors the backend `ShareLinkResponse` (camelCase via the BaseResponse alias
 * generator). NOTE: share-links is currently a backend stub — list returns `[]`
 * and revoke is a no-op — so only fields the backend actually emits are typed
 * here. There is no `id`/`url` on the response; the identifier is `linkId`.
 */
export interface AssetShareLink {
  /** Share link ID */
  linkId: string;
  /** ID of the asset this link shares */
  assetId: string;
  /** What the link shares: the asset or a segment of it. */
  subject: AssetRef | AssetSegmentRef;
  /** The subject's canonical key. */
  subjectKey: string;
  /** Epoch seconds (or ISO string) when the link was created; null if unknown */
  createdAt: number | string | null;
  /** User ID who created the link; null if unknown */
  createdBy: string | null;
  /** Epoch seconds (or ISO string) when the link expires; null if never */
  expiresAt: number | string | null;
  /** Whether download is allowed */
  allowDownload: boolean;
  /** Whether the link is password protected */
  hasPassword: boolean;
  /** View count */
  viewCount: number;
  /** Whether the link is currently active */
  active: boolean;
}

/**
 * Input for creating a share link
 */
export interface CreateShareLinkInput {
  /** Asset ID to share */
  assetId: string;
  /** Expiration in hours (null for never) */
  expiresInHours?: number | null;
  /** Whether to allow download */
  allowDownload?: boolean;
  /** Optional password protection */
  password?: string;
  /** What to share: the asset (default) or a segment of it. */
  subject?: AssetRef | AssetSegmentRef;
}
