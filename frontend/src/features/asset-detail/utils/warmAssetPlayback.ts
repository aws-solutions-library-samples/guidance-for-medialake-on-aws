/**
 * Start an asset's playback work while its page is still rendering, for the assets that
 * play in Omakase only.
 *
 * - A live-source asset: the TAMS resolve (same query the player reads, so it is not
 *   repeated), a connection to the store's segment host when an earlier visit recorded
 *   it, the player's chunk and the Omakase bundle.
 * - A video asset: the Omakase bundle.
 * - Anything else (an image, an audio file, a document): nothing; its viewer never loads
 *   Omakase, so warming it would be a wasted download.
 *
 * Fire-and-forget: the page never waits on it, and the player's own hook retries anything
 * that failed here. The player modules are dynamic imports, and every static import here
 * is a leaf module (never a feature barrel), because the asset route's loader calls this
 * from the eager route module.
 */

import type { QueryClient } from '@tanstack/react-query';
import { sourcePlaybackQuery } from '@/features/asset-detail/api/playback';
import { isLiveSourceAsset, sourcePlaybackPhase } from '@/features/asset-detail/utils/liveSource';
import type { Asset } from '@/features/asset-detail/types';
import { preconnectSegmentOrigin } from '@/shared/player/segmentPreconnect';

function warmLiveSourcePlayback(queryClient: QueryClient, asset: Asset): void {
  const phase = sourcePlaybackPhase(asset.mediaTimeline?.liveness);
  void queryClient.prefetchQuery(sourcePlaybackQuery(asset.assetId, phase));
  preconnectSegmentOrigin(asset.connectorId);
  void import('@/features/asset-detail/components/players/video/LiveSourcePlayer')
    .then(() => import('@/shared/player'))
    .then(({ preloadOmakasePlayer }) => preloadOmakasePlayer())
    .catch(() => {
      // Best-effort: the lazy player import retries on mount.
    });
}

function warmVideoPlayback(): void {
  void import('@/shared/player/useOmakasePlayer')
    .then(({ preloadOmakasePlayer }) => preloadOmakasePlayer())
    .catch(() => {
      // Best-effort: the player loads Omakase itself on mount.
    });
}

export function warmAssetPlayback(queryClient: QueryClient, asset: Asset): void {
  if (isLiveSourceAsset(asset)) {
    warmLiveSourcePlayback(queryClient, asset);
  } else if (asset.type === 'video') {
    warmVideoPlayback();
  }
}
