/**
 * useMomentPoster draws the filmstrip frame when the asset has one, and the owning
 * asset's thumbnail when it does not (a live source's derived hour has a poster but no
 * filmstrip).
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
const get = vi.fn();
vi.mock('@/shared/api', () => ({ api: { get: (path: string) => get(path) } }));
vi.mock('@/shared/api/mediaSession', () => ({ whenMediaSessionReady: () => Promise.resolve() }));
const resolveFilmstripUrl = vi.fn();
vi.mock('@/shared/media/filmstripSource', () => ({
  resolveFilmstripUrl: (assetId: string) => resolveFilmstripUrl(assetId),
}));

import { useMomentPoster } from '../momentPoster';

const POSTER =
  '/media/thumb/tenant/default/assets/a-1/representations/rep-poster-1/sha256-x/poster.jpg';

const wrap = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
};

describe('useMomentPoster', () => {
  beforeEach(() => {
    get.mockReset();
    resolveFilmstripUrl.mockReset();
    get.mockResolvedValue({
      data: { assetId: 'a-1', assetType: 'video', representations: [], thumbnailPath: POSTER },
    });
  });

  it("falls back to the asset's thumbnail when the asset has no filmstrip", async () => {
    resolveFilmstripUrl.mockResolvedValue(null);
    const { result } = renderHook(() => useMomentPoster('a-1', 137_449), { wrapper: wrap() });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.imageUrl).toBe(POSTER);
    // The fallback is not a frame at the moment, so no frame position is claimed.
    expect(result.current.frameAtMs).toBeUndefined();
    expect(result.current.filmstripUrl).toBeUndefined();
  });

  it('prefers the filmstrip frame at the moment over the thumbnail', async () => {
    resolveFilmstripUrl.mockResolvedValue('https://cdn.example/fs/filmstrip.vtt');
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        status: 200,
        ok: true,
        text: () =>
          Promise.resolve(
            'WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nf0.jpg\n\n00:00:01.000 --> 00:00:02.000\nf1.jpg\n'
          ),
      })
    );
    const { result } = renderHook(() => useMomentPoster('a-1', 1_200), { wrapper: wrap() });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.imageUrl).toMatch(/f1\.jpg$/);
    expect(result.current.frameAtMs).toBe(1_000);
    vi.unstubAllGlobals();
  });
});
