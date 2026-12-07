/**
 * Live asset status — frame guard, cache patching, WS event flow.
 *
 * Validates:
 * 1. isAssetStatusFrame rejects every malformed shape
 * 2. patchCachedAsset flips the matching item in infinite-list caches
 *    (assets pages + search pages) without touching other items
 * 3. A simulated `theme-ws-message` frame patches the cached list WITHOUT
 *    a refetch; invalidation is debounced (no subscription churn)
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { isAssetStatusFrame } from '../wsContract';
import { patchCachedAsset, applyStatusFrame, useAssetStatusLive } from '../useAssetStatusLive';
import type { AssetStatusFrame } from '../wsContract';

vi.mock('@/features/auth', () => ({
  useAuthUser: () => ({ tenantId: 't-1', userId: 'u-1' }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

const FRAME: AssetStatusFrame = {
  type: 'asset.status',
  assetId: 'a-2',
  status: 'active',
  progress: undefined,
};

// 1. Frame guard

describe('isAssetStatusFrame', () => {
  it('accepts valid frames (with and without progress)', () => {
    expect(isAssetStatusFrame(FRAME)).toBe(true);
    expect(
      isAssetStatusFrame({ type: 'asset.status', assetId: 'a', status: 'processing', progress: 40 })
    ).toBe(true);
  });

  it('rejects malformed shapes', () => {
    expect(isAssetStatusFrame(null)).toBe(false);
    expect(isAssetStatusFrame(undefined)).toBe(false);
    expect(isAssetStatusFrame('asset.status')).toBe(false);
    expect(isAssetStatusFrame({ type: 'asset.status' })).toBe(false);
    expect(isAssetStatusFrame({ type: 'asset.status', assetId: '', status: 'active' })).toBe(false);
    expect(isAssetStatusFrame({ type: 'asset.status', assetId: 'a', status: 'mystery' })).toBe(
      false
    );
    expect(
      isAssetStatusFrame({ type: 'asset.status', assetId: 'a', status: 'active', progress: NaN })
    ).toBe(false);
    expect(isAssetStatusFrame({ type: 'other', assetId: 'a', status: 'active' })).toBe(false);
  });
});

// 2. Cache patching

describe('patchCachedAsset', () => {
  const assetsInfinitePayload = {
    pages: [
      {
        data: {
          items: [
            { assetId: 'a-1', title: 'one', status: 'processing' },
            { assetId: 'a-2', title: 'two', status: 'processing' },
          ],
        },
      },
    ],
    pageParams: [null],
  };

  it('flips only the matching raw asset item', () => {
    const patched = patchCachedAsset(assetsInfinitePayload, FRAME);
    expect(patched.pages[0].data.items[1].status).toBe('active');
    expect(patched.pages[0].data.items[0].status).toBe('processing');
    // Untouched siblings keep referential identity.
    expect(patched.pages[0].data.items[0]).toBe(assetsInfinitePayload.pages[0].data.items[0]);
    // Input is not mutated.
    expect(assetsInfinitePayload.pages[0].data.items[1].status).toBe('processing');
  });

  it('flips a search hit (id key) and writes progress when present', () => {
    const searchPayload = {
      pages: [{ items: [{ id: 'a-2', name: 'two', status: 'processing' }] }],
    };
    const patched = patchCachedAsset(searchPayload, {
      type: 'asset.status',
      assetId: 'a-2',
      status: 'processing',
      progress: 55,
    });
    expect(patched.pages[0].items[0]).toMatchObject({ status: 'processing', progress: 55 });
  });

  it('is identity (same reference) when nothing matches', () => {
    const patched = patchCachedAsset(assetsInfinitePayload, {
      ...FRAME,
      assetId: 'ghost',
    });
    expect(patched).toBe(assetsInfinitePayload);
  });
});

// 3. WS event flow

describe('useAssetStatusLive', () => {
  let queryClient: QueryClient;

  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );

  beforeEach(() => {
    vi.useFakeTimers();
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData(['assets', 'list', {}], {
      pages: [{ data: { items: [{ assetId: 'a-2', status: 'processing' }] } }],
      pageParams: [null],
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  function dispatchFrame(detail: unknown) {
    window.dispatchEvent(new CustomEvent('theme-ws-message', { detail }));
  }

  it('subscribes the tenant channel on mount', () => {
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);

    renderHook(() => useAssetStatusLive(), { wrapper });

    window.removeEventListener('realtime-ws-send', onSend);
    expect(sent).toContainEqual({ type: 'subscribe', channel: 'assets:tenant:t-1' });
  });

  it('a valid frame patches the cached list without a refetch; invalidate is debounced', () => {
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    renderHook(() => useAssetStatusLive(), { wrapper });

    act(() => {
      dispatchFrame({ type: 'asset.status', assetId: 'a-2', status: 'active' });
    });

    const cached = queryClient.getQueryData<{
      pages: Array<{ data: { items: Array<{ status: string }> } }>;
    }>(['assets', 'list', {}]);
    expect(cached?.pages[0].data.items[0].status).toBe('active');
    // No immediate invalidate — it is debounced.
    expect(invalidateSpy).not.toHaveBeenCalled();

    // A burst of frames coalesces into ONE deferred invalidate pass.
    act(() => {
      dispatchFrame({ type: 'asset.status', assetId: 'a-2', status: 'published' });
      vi.advanceTimersByTime(2100);
    });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['assets'] });
  });

  it('malformed frames are silent no-ops', () => {
    renderHook(() => useAssetStatusLive(), { wrapper });
    act(() => {
      dispatchFrame({ type: 'asset.status', assetId: 'a-2', status: 'not-a-status' });
      dispatchFrame({ type: 'asset.status' });
    });
    const cached = queryClient.getQueryData<{
      pages: Array<{ data: { items: Array<{ status: string }> } }>;
    }>(['assets', 'list', {}]);
    expect(cached?.pages[0].data.items[0].status).toBe('processing');
  });

  it('applyStatusFrame also patches search caches', () => {
    queryClient.setQueryData(['search', 'results', { q: 'x' }], {
      pages: [{ items: [{ id: 'a-2', status: 'processing' }] }],
    });
    applyStatusFrame(queryClient, { type: 'asset.status', assetId: 'a-2', status: 'quarantined' });
    const cached = queryClient.getQueryData<{
      pages: Array<{ items: Array<{ status: string }> }>;
    }>(['search', 'results', { q: 'x' }]);
    expect(cached?.pages[0].items[0].status).toBe('quarantined');
  });
});
