/**
 * useCreateReviewRequest — the new review shows on the asset's Reviews panel at once.
 *
 * The asset-scoped list is read from a projection that lags the write, so refetching it
 * straight after the POST came back without the new review. The hook puts the created
 * review into those cached lists and marks them stale without refetching them.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import { useCreateReviewRequest } from '../reviewHooks';
import { reviewKeys } from '../reviewKeys';
import type { Review } from '../../types/review';

let queryClient: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) =>
  createElement(QueryClientProvider, { client: queryClient }, children);

const created = {
  reviewId: 'rev-new',
  title: 'New',
  status: 'pending',
  assets: [{ assetId: 'asset-1', role: 'primary', subjects: [] }],
} as unknown as Review;

beforeEach(() => {
  vi.clearAllMocks();
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

describe('useCreateReviewRequest', () => {
  it('adds the created review to that asset’s cached list without refetching it', async () => {
    const assetKey = reviewKeys.list({ assetId: 'asset-1' } as never);
    const otherAssetKey = reviewKeys.list({ assetId: 'asset-2' } as never);
    queryClient.setQueryData(assetKey, []);
    queryClient.setQueryData(otherAssetKey, []);
    vi.mocked(api.post).mockResolvedValueOnce({ data: created });

    const { result } = renderHook(() => useCreateReviewRequest(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({} as never);
    });

    expect(queryClient.getQueryData<Review[]>(assetKey)?.map((r) => r.reviewId)).toEqual([
      'rev-new',
    ]);
    expect(queryClient.getQueryState(assetKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryData<Review[]>(otherAssetKey)).toEqual([]);
    // No refetch of the lagging asset list (nothing is subscribed to refetch the others).
    expect(api.get).not.toHaveBeenCalled();
  });

  it('does not add the review twice when the list already has it', async () => {
    const assetKey = reviewKeys.list({ assetId: 'asset-1' } as never);
    queryClient.setQueryData(assetKey, [{ id: 'rev-new', title: 'New' }]);
    vi.mocked(api.post).mockResolvedValueOnce({ data: created });

    const { result } = renderHook(() => useCreateReviewRequest(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({} as never);
    });

    expect(queryClient.getQueryData<unknown[]>(assetKey)).toHaveLength(1);
  });
});
