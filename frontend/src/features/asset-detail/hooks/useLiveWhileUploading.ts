/**
 * Keeps the asset page current while the asset's upload is still arriving.
 *
 * An asset registered from the first part of a multipart upload (S3 GetPart) grows
 * while the page is open: a streaming transcript adds a chunk to `audio.transcript`
 * every few seconds, and the asset leaves `receiving` when the upload completes. No
 * realtime frame announces either yet, so the page re-reads on an interval: the
 * segment plane (lanes and marker bars) and the asset itself (so the Uploading markers
 * clear when the upload completes).
 *
 * It keeps refreshing the lanes for a grace period after the upload completes, because
 * the last chunks are transcribed after their audio arrives, then stops. A realtime
 * `segment` frame will replace the interval; this is the fallback until then.
 */

import { useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { RECEIVING_STORAGE_STATUS } from '@/shared/components/cards';
import { assetDetailKeys } from '../api/keys';
import { invalidateSegmentPlane } from '../api/segments';
import type { Asset } from '../types';

/** How often the page re-reads while the upload is arriving. */
export const UPLOADING_REFRESH_MS = 10_000;
/** How long it keeps re-reading the lanes after the upload completes. */
export const AFTER_UPLOAD_GRACE_MS = 180_000;

type UploadingShape = Pick<Asset, 'effectiveStorageStatus'> & {
  representations?: Array<{
    effectiveStorageStatus?: string | null;
    components?: Array<{ locations?: Array<{ storageStatus?: string | null }> }>;
  }>;
};

/** Whether any part of the asset is still being uploaded. The representation's own
 *  rollup is null while receiving (observed live), so its locations are read too. */
export function isAssetUploading(asset: UploadingShape | null | undefined): boolean {
  if (!asset) return false;
  if (asset.effectiveStorageStatus === RECEIVING_STORAGE_STATUS) return true;
  return (asset.representations ?? []).some(
    (rep) =>
      rep.effectiveStorageStatus === RECEIVING_STORAGE_STATUS ||
      (rep.components ?? []).some((comp) =>
        (comp.locations ?? []).some((loc) => loc.storageStatus === RECEIVING_STORAGE_STATUS)
      )
  );
}

export function useLiveWhileUploading(
  assetId: string,
  asset: UploadingShape | null | undefined
): boolean {
  const queryClient = useQueryClient();
  const uploading = isAssetUploading(asset);
  // When the page last saw the upload in progress; null if it never did. Written in the
  // effect's cleanup, when an uploading period ends, so the grace runs from that moment.
  const lastUploadingAt = useRef<number | null>(null);

  useEffect(() => {
    if (!uploading && lastUploadingAt.current === null) return undefined;
    const timer = window.setInterval(() => {
      const since = lastUploadingAt.current;
      const inGrace = since !== null && Date.now() - since < AFTER_UPLOAD_GRACE_MS;
      if (!uploading && !inGrace) {
        window.clearInterval(timer);
        return;
      }
      void invalidateSegmentPlane(queryClient, assetId);
      if (uploading) {
        // Exact: a prefix invalidation would also re-sign the playback URL and
        // refetch every panel.
        void queryClient.invalidateQueries({
          queryKey: assetDetailKeys.detail(assetId),
          exact: true,
        });
      }
    }, UPLOADING_REFRESH_MS);
    return () => {
      window.clearInterval(timer);
      if (uploading) lastUploadingAt.current = Date.now();
    };
  }, [assetId, queryClient, uploading]);

  return uploading;
}
