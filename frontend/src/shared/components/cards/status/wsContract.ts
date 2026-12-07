/**
 * Asset live-status frame contract — THE one typed module for the shape
 * The backend publishes these via the generalized realtime
 * transport (RealtimePublishRequested envelope) on the tenant channel:
 *
 *   channel: `assets:tenant:{tenantId}`
 *   frame:   { type: 'asset.status', assetId, status, progress? }
 *
 * If the backend never emits these frames, the listener is a silent no-op —
 * no polling fallback, no errors.
 */

import type { AssetStatus } from '@/features/asset-detail/types/asset.types';

export const ASSET_STATUS_FRAME_TYPE = 'asset.status';

export interface AssetStatusFrame {
  type: typeof ASSET_STATUS_FRAME_TYPE;
  assetId: string;
  status: AssetStatus;
  /** 0..100, present during uploading/processing. */
  progress?: number;
}

const ASSET_STATUS_VALUES: ReadonlySet<string> = new Set([
  'draft',
  'uploading',
  'processing',
  'active',
  'published',
  'in_review',
  'approved',
  'quarantined',
  'archived',
  'deleted',
  'trashed',
  'purging',
  'error',
]);

/** Total guard — malformed frames are rejected, never thrown on. */
export function isAssetStatusFrame(detail: unknown): detail is AssetStatusFrame {
  if (typeof detail !== 'object' || detail === null) return false;
  const frame = detail as Record<string, unknown>;
  return (
    frame.type === ASSET_STATUS_FRAME_TYPE &&
    typeof frame.assetId === 'string' &&
    frame.assetId.length > 0 &&
    typeof frame.status === 'string' &&
    ASSET_STATUS_VALUES.has(frame.status) &&
    (frame.progress === undefined ||
      (typeof frame.progress === 'number' && Number.isFinite(frame.progress)))
  );
}
