/**
 * `useInPlayerDownload` resolves the viewing proxy only for an asset that can have one.
 *
 * A live-source asset plays TAMS through its own resolve; a second, proxy-only resolve
 * here repeated a POST /resolve on every live page load to learn nothing (a live source
 * has no representation to pin, so the download item is `{assetId}` either way).
 */
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const useAssetPlayback = vi.hoisted(() =>
  vi.fn<(assetId: string | undefined) => { data: undefined }>(() => ({ data: undefined }))
);
vi.mock('../../api/playback', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/playback')>()),
  useAssetPlayback,
}));
vi.mock('@/features/downloads', () => ({
  useDownloads: () => ({ download: vi.fn(), canDownload: true, isStarting: false }),
}));

import { useInPlayerDownload } from '../useInPlayerDownload';
import { assetDetailKeys } from '../../api/keys';

const ASSET = '01a1d51f5cab_9b7c045a44bd';

function render(cachedAsset?: Record<string, unknown>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (cachedAsset) client.setQueryData(assetDetailKeys.detail(ASSET), cachedAsset);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  renderHook(() => useInPlayerDownload(ASSET), { wrapper });
}

beforeEach(() => useAssetPlayback.mockClear());

describe('useInPlayerDownload', () => {
  it('does not resolve a live-source asset', () => {
    render({ assetId: ASSET, sourceRef: { kind: 'tams' }, mediaTimeline: { liveness: 'live' } });
    expect(useAssetPlayback).toHaveBeenCalled();
    expect(useAssetPlayback.mock.calls.every(([id]) => id === undefined)).toBe(true);
  });

  it('resolves a file asset', () => {
    render({ assetId: ASSET, assetType: 'video' });
    expect(useAssetPlayback).toHaveBeenLastCalledWith(ASSET);
  });

  it('keeps the resolve when the asset is not cached yet', () => {
    render();
    expect(useAssetPlayback).toHaveBeenLastCalledWith(ASSET);
  });
});
