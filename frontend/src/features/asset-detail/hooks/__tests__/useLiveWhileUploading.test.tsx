import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import {
  AFTER_UPLOAD_GRACE_MS,
  UPLOADING_REFRESH_MS,
  isAssetUploading,
  useLiveWhileUploading,
} from '../useLiveWhileUploading';
import { assetDetailKeys } from '../../api/keys';
import { segmentKeys } from '../../api/segments';

const ASSET = 'ast-1';
const receiving = { effectiveStorageStatus: 'receiving' };
const available = { effectiveStorageStatus: 'available' };

function setup() {
  const client = new QueryClient();
  const spy = vi.spyOn(client, 'invalidateQueries');
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { spy, wrapper };
}

const segmentCalls = (spy: ReturnType<typeof vi.spyOn>) =>
  spy.mock.calls.filter(
    ([filters]: unknown[]) =>
      JSON.stringify((filters as { queryKey: unknown }).queryKey) ===
      JSON.stringify(segmentKeys.all(ASSET))
  ).length;

describe('isAssetUploading', () => {
  it('reads the asset rollup and the source locations', () => {
    expect(isAssetUploading(receiving)).toBe(true);
    expect(isAssetUploading(available)).toBe(false);
    expect(
      isAssetUploading({
        effectiveStorageStatus: null,
        representations: [
          {
            effectiveStorageStatus: null,
            components: [{ locations: [{ storageStatus: 'receiving' }] }],
          },
        ],
      })
    ).toBe(true);
    expect(isAssetUploading(undefined)).toBe(false);
  });
});

describe('useLiveWhileUploading', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('re-reads the lanes and the asset while the upload arrives', () => {
    const { spy, wrapper } = setup();
    renderHook(() => useLiveWhileUploading(ASSET, receiving), { wrapper });
    vi.advanceTimersByTime(UPLOADING_REFRESH_MS * 3);
    expect(segmentCalls(spy)).toBe(3);
    expect(spy).toHaveBeenCalledWith({ queryKey: assetDetailKeys.detail(ASSET), exact: true });
  });

  it('keeps re-reading the lanes for a grace period after the upload, then stops', () => {
    const { spy, wrapper } = setup();
    const { rerender } = renderHook(({ a }) => useLiveWhileUploading(ASSET, a), {
      wrapper,
      initialProps: { a: receiving as typeof receiving | typeof available },
    });
    rerender({ a: available });
    spy.mockClear();
    vi.advanceTimersByTime(UPLOADING_REFRESH_MS);
    expect(segmentCalls(spy)).toBe(1);
    // the asset itself is no longer re-read
    expect(spy).not.toHaveBeenCalledWith({ queryKey: assetDetailKeys.detail(ASSET), exact: true });
    vi.advanceTimersByTime(AFTER_UPLOAD_GRACE_MS + UPLOADING_REFRESH_MS * 3);
    const total = segmentCalls(spy);
    vi.advanceTimersByTime(UPLOADING_REFRESH_MS * 5);
    expect(segmentCalls(spy)).toBe(total);
  });

  it('does nothing for an asset that was never uploading', () => {
    const { spy, wrapper } = setup();
    renderHook(() => useLiveWhileUploading(ASSET, available), { wrapper });
    vi.advanceTimersByTime(UPLOADING_REFRESH_MS * 5);
    expect(spy).not.toHaveBeenCalled();
  });
});
