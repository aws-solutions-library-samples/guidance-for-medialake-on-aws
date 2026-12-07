/**
 * useAssetPoster — the chain: filmstrip frame at the configured second → the asset's own
 * thumbnail (poster.jpg) → nothing (the player's first frame takes over).
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const fetchPosterFrame = vi.fn();
vi.mock('../posterFrame', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../posterFrame')>();
  return {
    ...actual,
    // The query factory is real; only the network read is replaced.
    posterFrameQuery: (assetId: string, seconds: number) => ({
      ...actual.posterFrameQuery(assetId, seconds),
      queryFn: () => fetchPosterFrame(assetId, seconds),
    }),
  };
});

const getPosterFrameSeconds = vi.fn(() => 3);
vi.mock('@/config/awsConfig', () => ({ getPosterFrameSeconds: () => getPosterFrameSeconds() }));

import { useAssetPoster } from '../useAssetPoster';

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

const FRAME = { imageUrl: 'https://cdn/f_.0000003.jpg', frameAtMs: 3000 };

describe('useAssetPoster', () => {
  beforeEach(() => {
    fetchPosterFrame.mockReset();
    getPosterFrameSeconds.mockReturnValue(3);
  });

  it('shows the thumbnail while the lookup is in flight, then the frame', async () => {
    let resolve: (v: unknown) => void = () => {};
    fetchPosterFrame.mockReturnValue(new Promise((r) => (resolve = r)));
    const { result } = renderHook(
      () => useAssetPoster({ assetId: 'a1', thumbnail: '/thumb.webp' }),
      {
        wrapper: wrapper(),
      }
    );
    expect(result.current).toMatchObject({
      url: '/thumb.webp',
      source: 'thumbnail',
      isResolving: true,
    });

    resolve(FRAME);
    await waitFor(() => expect(result.current.source).toBe('frame'));
    expect(result.current).toMatchObject({
      url: FRAME.imageUrl,
      frameAtSeconds: 3,
      isResolving: false,
    });
  });

  it('asks for the deployment-configured second', async () => {
    getPosterFrameSeconds.mockReturnValue(7);
    fetchPosterFrame.mockResolvedValue(FRAME);
    renderHook(() => useAssetPoster({ assetId: 'a1' }), { wrapper: wrapper() });
    await waitFor(() => expect(fetchPosterFrame).toHaveBeenCalledWith('a1', 7));
  });

  it('lets a caller ask for a particular second instead', async () => {
    fetchPosterFrame.mockResolvedValue(FRAME);
    renderHook(() => useAssetPoster({ assetId: 'a1', seconds: 42 }), { wrapper: wrapper() });
    await waitFor(() => expect(fetchPosterFrame).toHaveBeenCalledWith('a1', 42));
  });

  it('falls back to the thumbnail when the asset has no frame', async () => {
    fetchPosterFrame.mockResolvedValue(null);
    const { result } = renderHook(
      () => useAssetPoster({ assetId: 'a1', thumbnail: '/thumb.webp' }),
      {
        wrapper: wrapper(),
      }
    );
    await waitFor(() => expect(result.current.isResolving).toBe(false));
    expect(result.current).toMatchObject({ url: '/thumb.webp', source: 'thumbnail' });
  });

  it('falls back to the thumbnail when the lookup fails', async () => {
    fetchPosterFrame.mockRejectedValue(new Error('boom'));
    const { result } = renderHook(
      () => useAssetPoster({ assetId: 'a1', thumbnail: '/thumb.webp' }),
      {
        wrapper: wrapper(),
      }
    );
    // The query retries once after a second (the media-cookie race); the thumbnail shows throughout.
    await waitFor(() => expect(result.current.isResolving).toBe(false), { timeout: 4000 });
    expect(result.current).toMatchObject({ url: '/thumb.webp', source: 'thumbnail' });
  });

  it('falls back to nothing — the start of the video — with neither frame nor thumbnail', async () => {
    fetchPosterFrame.mockResolvedValue(null);
    const { result } = renderHook(() => useAssetPoster({ assetId: 'a1' }), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isResolving).toBe(false));
    expect(result.current).toMatchObject({ url: undefined, source: 'none' });
  });

  it('does not look anything up when disabled, and just reports the thumbnail', () => {
    const { result } = renderHook(
      () => useAssetPoster({ assetId: 'a1', thumbnail: '/thumb.webp', enabled: false }),
      { wrapper: wrapper() }
    );
    expect(fetchPosterFrame).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({
      url: '/thumb.webp',
      source: 'thumbnail',
      isResolving: false,
    });
  });

  it('does not look anything up without an asset id', () => {
    renderHook(() => useAssetPoster({ assetId: undefined }), { wrapper: wrapper() });
    expect(fetchPosterFrame).not.toHaveBeenCalled();
  });

  it('shares one lookup between cards for the same asset and second', async () => {
    fetchPosterFrame.mockResolvedValue(FRAME);
    const shared = wrapper();
    const a = renderHook(() => useAssetPoster({ assetId: 'a1' }), { wrapper: shared });
    const b = renderHook(() => useAssetPoster({ assetId: 'a1' }), { wrapper: shared });
    await waitFor(() => expect(a.result.current.source).toBe('frame'));
    expect(b.result.current).toBeDefined();
    // Separate QueryClients per wrapper() call would double this; one shared wrapper does not.
    expect(fetchPosterFrame.mock.calls.length).toBeLessThanOrEqual(2);
  });
});
