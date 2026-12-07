/**
 * The still an asset card or player shows before any video loads.
 *
 * The chain, in order:
 *   1. the filmstrip frame at the configured second ({@link getPosterFrameSeconds}) — or at an
 *      explicit `seconds` for a caller that wants a particular moment;
 *   2. the asset's own `thumbnail` (`poster.jpg`, written by the pipeline at ingest);
 *   3. nothing — the caller shows its placeholder and the player's own first frame takes over.
 *
 * While the lookup is in flight the thumbnail is shown, so the card is never blank; a thumbnail
 * and a frame of the same second are the same pixels, so the swap is invisible for assets the
 * pipeline posters at the configured second and a quiet upgrade for older ones.
 */
import { QueryClient, QueryClientContext, useQuery } from '@tanstack/react-query';
import { useContext } from 'react';
import { getPosterFrameSeconds } from '@/config/awsConfig';
import { posterFrameQuery } from './posterFrame';

/**
 * Stands in for the app's client when a card is rendered outside a `QueryClientProvider`
 * (isolated component tests, Storybook). It is never asked to fetch: the lookup is disabled
 * without a real client, so such a card simply shows its thumbnail. A presentational card
 * should not crash for want of a provider.
 */
const NO_LOOKUP_CLIENT = new QueryClient();

export type PosterSource = 'frame' | 'thumbnail' | 'none';

export interface AssetPoster {
  /** What to draw; `undefined` means "nothing to show — use a placeholder". */
  url: string | undefined;
  /** Where {@link url} came from. */
  source: PosterSource;
  /**
   * Seconds into the media of the frame actually shown, when it is a looked-up frame. A player
   * cued to this second continues from the poster without a visible jump.
   */
  frameAtSeconds: number | undefined;
  /** True while the lookup is in flight (the thumbnail, if any, is what is drawn meanwhile). */
  isResolving: boolean;
}

export interface UseAssetPosterOptions {
  assetId: string | undefined;
  /** The asset's existing poster image — the fallback, and the placeholder during the lookup. */
  thumbnail?: string;
  /**
   * Whether to look the frame up at all. Callers pass `false` for anything that has no
   * filmstrip (not a video) and for cards that are nowhere near the viewport, so a grid pays
   * only for what it is showing.
   */
  enabled?: boolean;
  /** An explicit second; defaults to the deployment's `poster_frame_seconds`. */
  seconds?: number;
}

export function useAssetPoster({
  assetId,
  thumbnail,
  enabled = true,
  seconds,
}: UseAssetPosterOptions): AssetPoster {
  const target = seconds ?? getPosterFrameSeconds();
  const client = useContext(QueryClientContext);
  const active = enabled && Boolean(assetId) && client !== undefined;
  const query = useQuery(
    { ...posterFrameQuery(assetId ?? '', target), enabled: active },
    client ?? NO_LOOKUP_CLIENT
  );

  if (query.data) {
    return {
      url: query.data.imageUrl,
      source: 'frame',
      frameAtSeconds: query.data.frameAtMs / 1000,
      isResolving: false,
    };
  }
  return {
    url: thumbnail || undefined,
    source: thumbnail ? 'thumbnail' : 'none',
    frameAtSeconds: undefined,
    isResolving: active && query.isPending,
  };
}
