/**
 * Download what the player is showing.
 *
 * The header's Download and the fallback/archive viewers' buttons all call this: a
 * file picked in the Files rail wins (it is what the player is on), else the
 * representation the player resolved, else nothing pinned — which the server answers
 * with the viewing proxy, then the original.
 */

import { useCallback } from 'react';
import { useDownloads, type DownloadItem } from '@/features/downloads';
import { useAssetPlayback } from '../api/playback';
import { useAsset } from '../api/queries';
import { usePlaybackSelection } from '../store/assetDetailStore';
import { isLiveSourceAsset } from '../utils/liveSource';

export function inPlayerDownloadItem(
  assetId: string,
  selection: { representationId?: string; componentId?: string } | null,
  resolvedRepresentationId: string | null | undefined
): DownloadItem {
  if (selection?.representationId) {
    return {
      assetId,
      representationId: selection.representationId,
      componentId: selection.componentId || undefined,
    };
  }
  if (resolvedRepresentationId) return { assetId, representationId: resolvedRepresentationId };
  return { assetId };
}

export function useInPlayerDownload(assetId: string | undefined) {
  const { download, canDownload, isStarting } = useDownloads();
  const selection = usePlaybackSelection(assetId);
  // Read the page's cached asset without fetching it. A live-source asset has no
  // viewing proxy and so no representation to pin: its resolve would only repeat
  // the player's own (a second POST /resolve on every live page load) to answer the
  // `{assetId}` item it gets anyway. An asset not yet in the cache keeps the resolve.
  const { data: cached } = useAsset(assetId ?? '', { enabled: false });
  const { data: playback } = useAssetPlayback(isLiveSourceAsset(cached) ? undefined : assetId);

  const downloadInPlayer = useCallback(() => {
    if (!assetId) return;
    void download([inPlayerDownloadItem(assetId, selection, playback?.representationId)]);
  }, [assetId, download, playback?.representationId, selection]);

  return { downloadInPlayer, canDownload, isStarting };
}
