/**
 * Queue work hooks — Next, claim and release.
 *
 * `POST reviews/queues/{id}/next` returns the claimed review, or an empty object
 * (`data: {}`, NOT a 404) when there is nothing the caller can take. `useNextReview` must
 * surface the empty case as `null` so the page shows "No reviews pending" instead of
 * navigating nowhere. A claimed or released review replaces the cached detail at once.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import { useClaimReview, useNextReview, useReleaseReview } from '../reviewHooks';
import { reviewKeys } from '../reviewKeys';

let queryClient: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
});

describe('useNextReview', () => {
  it('claims from the named queue and resolves to null when nothing is left (data: {})', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ data: {} });
    const { result } = renderHook(() => useNextReview(), { wrapper });

    let next: unknown;
    await act(async () => {
      next = await result.current.mutateAsync('identity');
    });

    expect(api.post).toHaveBeenCalledWith('reviews/queues/identity/next');
    expect(next).toBeNull();
  });

  it('resolves to the claimed review and caches it', async () => {
    const review = { reviewId: 'rev-9', title: 'Next up', status: 'in_progress' };
    vi.mocked(api.post).mockResolvedValueOnce({ data: review });
    const { result } = renderHook(() => useNextReview(), { wrapper });

    let next: { reviewId?: string } | null | undefined;
    await act(async () => {
      next = (await result.current.mutateAsync('general')) as typeof next;
    });

    expect(next?.reviewId).toBe('rev-9');
    expect(queryClient.getQueryData(reviewKeys.detail('rev-9'))).toEqual(review);
  });

  it('does nothing until it is called', () => {
    renderHook(() => useNextReview(), { wrapper });
    expect(api.post).not.toHaveBeenCalled();
  });
});

describe('claim and release', () => {
  it('claim posts to the review and replaces the cached detail', async () => {
    const claimed = {
      reviewId: 'rev-1',
      claim: { userId: 'u1', expiresAt: '2999-01-01T00:00:00Z' },
    };
    vi.mocked(api.post).mockResolvedValueOnce({ data: claimed });
    const { result } = renderHook(() => useClaimReview(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('rev-1');
    });
    expect(api.post).toHaveBeenCalledWith('reviews/rev-1/claim');
    expect(queryClient.getQueryData(reviewKeys.detail('rev-1'))).toEqual(claimed);
  });

  it('release posts to the review', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ data: { reviewId: 'rev-1', assignees: [] } });
    const { result } = renderHook(() => useReleaseReview(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('rev-1');
    });
    expect(api.post).toHaveBeenCalledWith('reviews/rev-1/release');
  });
});
