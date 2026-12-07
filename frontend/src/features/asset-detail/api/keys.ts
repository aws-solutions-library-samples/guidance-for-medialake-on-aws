/**
 * Query Key Factory — Asset Detail
 *
 * The asset detail page loads the canonical asset resource at `/assets/{id}`,
 * so these keys are DERIVED from the shared `assetQueryKeys` factory — the
 * single source of truth for the `['assets']` cache namespace — instead of
 * declaring a second, independent `['assets']` root.
 *
 * Deriving (rather than re-declaring) guarantees the asset-detail and
 * assets-list features address the SAME cache entries by construction: e.g.
 * `assetDetailKeys.detail(id)` is identical to `assetQueryKeys.detail(id)`, so
 * a write through one factory is observed by the other and invalidation on the
 * shared root propagates to both. Metadata/permissions/version sub-keys hang
 * off the canonical detail key.
 *
 * Compatibility with `assetQueryKeys` is asserted by
 * `features/assets/__tests__/queryKeyCompatibility.property.test.ts`.
 */

import { assetQueryKeys } from '@/features/assets/api';

/** Canonical `['assets']` root, shared with the assets-list feature. */
const root = assetQueryKeys.all;

export const assetDetailKeys = {
  /** Base key for all asset queries (shared canonical root). */
  all: root,

  /** Key for asset lists. */
  lists: () => [...root, 'list'] as const,

  /** Key for a specific asset list with filters. */
  list: (filters: Record<string, unknown>) => [...root, 'list', filters] as const,

  /** Key for asset details. */
  details: () => [...root, 'detail'] as const,

  /** Key for a specific asset detail — the `/assets/{id}` resource. */
  detail: (id: string) => assetQueryKeys.detail(id),

  /** Key for asset metadata (sub-resource of the asset detail). */
  metadata: (id: string) => [...assetQueryKeys.detail(id), 'metadata'] as const,

  /** Key for asset technical metadata */
  technicalMetadata: (id: string) => [...assetDetailKeys.metadata(id), 'technical'] as const,

  /** Key for asset AI metadata */
  aiMetadata: (id: string) => [...assetDetailKeys.metadata(id), 'ai'] as const,

  /** Key for asset editable metadata */
  editableMetadata: (id: string) => [...assetDetailKeys.metadata(id), 'editable'] as const,

  /** Key for asset permissions */
  permissions: (id: string) => [...assetQueryKeys.detail(id), 'permissions'] as const,

  /** Key for a signed, playable asset URL (sub-resource of the asset detail). */
  playback: (id: string, purpose: string) =>
    [...assetQueryKeys.detail(id), 'playback', purpose] as const,

  /** Key for asset versions */
  versions: (id: string) => [...assetQueryKeys.detail(id), 'versions'] as const,

  /** Key for a specific asset version */
  version: (id: string, versionId: string) => [...assetDetailKeys.versions(id), versionId] as const,
};
