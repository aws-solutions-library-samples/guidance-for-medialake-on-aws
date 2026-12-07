/**
 * `warmAssetPlayback` loads the Omakase bundle (about 1 MB) only for an asset that plays
 * in it: a video or a live source. An image, an audio file or a document page never
 * fetches it.
 */
import { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Asset } from '@/features/asset-detail/types';

const preload = vi.hoisted(() => vi.fn());
const preconnect = vi.hoisted(() => vi.fn());

vi.mock('@/shared/player', () => ({ preloadOmakasePlayer: preload }));
vi.mock('@/shared/player/useOmakasePlayer', () => ({ preloadOmakasePlayer: preload }));
vi.mock('@/shared/player/segmentPreconnect', () => ({ preconnectSegmentOrigin: preconnect }));
vi.mock('@/features/asset-detail/components/players/video/LiveSourcePlayer', () => ({}));

import { warmAssetPlayback } from '../warmAssetPlayback';

function asset(overrides: Record<string, unknown>): Asset {
  return { assetId: 'a1', name: 'Asset', ...overrides } as unknown as Asset;
}

/** Let the dynamic-import chains settle. */
async function settle(): Promise<void> {
  await vi.dynamicImportSettled();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe('warmAssetPlayback', () => {
  let queryClient: QueryClient;
  let prefetch: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    prefetch = vi.spyOn(queryClient, 'prefetchQuery').mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.clearAllMocks();
    queryClient.clear();
  });

  it('preloads Omakase once for a video asset and prefetches nothing', async () => {
    warmAssetPlayback(queryClient, asset({ type: 'video' }));
    await settle();
    expect(preload).toHaveBeenCalledTimes(1);
    expect(prefetch).not.toHaveBeenCalled();
    expect(preconnect).not.toHaveBeenCalled();
  });

  it.each(['image', 'audio', 'document', 'other'])('loads nothing for a %s asset', async (type) => {
    warmAssetPlayback(queryClient, asset({ type }));
    await settle();
    expect(preload).not.toHaveBeenCalled();
    expect(prefetch).not.toHaveBeenCalled();
    expect(preconnect).not.toHaveBeenCalled();
  });

  it('prefetches the TAMS resolve, preconnects and preloads Omakase for a live source', async () => {
    warmAssetPlayback(
      queryClient,
      asset({
        type: 'video',
        connectorId: 'conn-1',
        sourceRef: 'src-1',
        mediaTimeline: { start: '0', end: null, liveness: 'live' },
      })
    );
    await settle();
    expect(prefetch).toHaveBeenCalledTimes(1);
    expect(prefetch.mock.calls[0][0]).toMatchObject({
      queryKey: expect.arrayContaining(['source-tams:live']),
    });
    expect(preconnect).toHaveBeenCalledWith('conn-1');
    expect(preload).toHaveBeenCalledTimes(1);
  });
});
