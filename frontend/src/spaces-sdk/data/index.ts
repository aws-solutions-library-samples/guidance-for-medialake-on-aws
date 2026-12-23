/**
 * `@medialake/spaces-sdk/data` -- the typed API client, read hooks and permission checks.
 *
 * Read hooks only: no create, delete, bulk or share hooks in phase 1. Version 0.x: no
 * stability promise yet.
 */
export { api, ApiError, createResourceHooks } from '@/shared/api';
// `useAsset` exists twice. The assets feature's hook reads through the shared resource
// hooks and the API cache every other list uses; the asset-detail one adds player fields.
export { useAsset } from '@/features/assets/api';
export { useAssetBrowse } from '@/features/assets/api/browse';
export { useContentSearch } from '@/features/search/api';
export { useCollection, useCollections } from '@/features/collections/api/collections';
export { useCollectionItems } from '@/features/collections/api/items';
export { useEntities, useEntity } from '@/features/entities/api';
export { Can, PermissionGate, usePermission } from '@/authorization';
export { useRealtimeChannel } from '@/shared/realtime';
