/**
 * The asset page's player for the feature-size entity hero (`player="full"`), loaded on demand.
 *
 * Lazy so a grid that never arms one pays nothing for the asset-detail player, and so
 * the card layer takes no static import of the asset-detail feature.
 */

import { lazy, Suspense, type ReactNode } from 'react';
import type { AssetCardData } from '../../types';

const EmbeddedAssetPlayer = lazy(
  () => import('@/features/asset-detail/components/players/EmbeddedAssetPlayer')
);

export interface EmbeddedCardPlayerProps {
  data: AssetCardData;
  /** Where to open; the card's cue. */
  startSeconds?: number;
  /** Shown until the player has loaded. */
  poster: ReactNode;
  onPlayingChange: (playing: boolean) => void;
}

export function EmbeddedCardPlayer({
  data,
  startSeconds,
  poster,
  onPlayingChange,
}: EmbeddedCardPlayerProps) {
  return (
    <Suspense fallback={poster}>
      <EmbeddedAssetPlayer
        assetId={data.id}
        startSeconds={startSeconds}
        endSeconds={data.cueEndSeconds}
        parts={data.cueParts}
        rangeStartSeconds={data.cueRangeStartSeconds}
        guestJoinsSeconds={data.cueGuestSeconds}
        rangeKind={data.cueRangeKind}
        poster={poster}
        onPlayingChange={onPlayingChange}
        className="absolute inset-0 h-full w-full"
      />
    </Suspense>
  );
}
