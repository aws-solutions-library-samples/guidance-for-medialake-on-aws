/** Batch endpoint results -> `HydratedItem`. Pure, so the state rules are testable. */

import type { AssetResolveResult, EntityBatchResult, HydratedItem, HydrationInput } from '../types';

/**
 * The fetch identity of an item. Segments of one asset share the asset's entry, because a
 * segment is hydrated through its owning asset.
 */
export function hydrationTarget(input: HydrationInput): {
  kind: 'asset' | 'entity';
  id: string;
} {
  return { kind: input.kind === 'entity' ? 'entity' : 'asset', id: input.refId };
}

/**
 * One `POST assets/resolve` result. Returns `null` for a per-item server error, which is a
 * failure to look and must not be cached as an answer about the asset.
 */
export function mapAssetResult(result: AssetResolveResult): HydratedItem | null {
  if (result.decision === 'error') return null;
  if (result.decision === 'denied' || result.result === 'no_access') return { state: 'no_access' };
  if (result.decision !== 'resolved' || !result.asset) return { state: 'not_found' };
  const { asset } = result;
  return {
    state: asset.trashed ? 'trashed' : 'found',
    summary: {
      kind: 'asset',
      id: asset.id,
      title: asset.title,
      assetType: asset.type ?? null,
      status: asset.status ?? null,
      thumbnailPath: asset.thumbnailPath,
      proxyPath: asset.proxyPath,
      durationSeconds: asset.durationSeconds,
    },
  };
}

/** One `POST entities/batch-get` result. */
export function mapEntityResult(result: EntityBatchResult): HydratedItem {
  if (result.result === 'no_access') return { state: 'no_access' };
  if (result.result !== 'found') return { state: 'not_found' };
  return {
    state: result.trashed ? 'trashed' : 'found',
    summary: {
      kind: 'entity',
      id: result.entityId,
      entityTypeId: result.entityTypeId ?? null,
      name: result.name ?? null,
      status: result.status ?? null,
      thumbnail: result.thumbnail ?? undefined,
      thumbnailAssetType: result.thumbnailAssetType ?? undefined,
      mergedInto: result.mergedInto ?? null,
    },
  };
}
