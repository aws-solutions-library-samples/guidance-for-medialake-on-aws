/**
 * ReviewTable — assignee names that arrive AFTER the first paint still render.
 *
 * Live on a test deployment the queue table kept raw user ids for editors while every other surface
 * showed names: the directory answers a moment after the list, and the grid kept the
 * cells it built first.
 */

import { act, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { ReviewTable } from '../ReviewTable';
import { reviewCustomKeys } from '../../api/reviewKeys';
import type { Review } from '../../types/review';

const review = {
  reviewId: 'rev-1',
  title: 'Launch video',
  status: 'pending',
  priority: 'high',
  assignees: ['u-1'],
  teamId: null,
  createdByType: 'user',
} as unknown as Review;

describe('ReviewTable — late-arriving names', () => {
  it('replaces the raw id once the directory loads', async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    // Directory not loaded yet: the query is pending.
    const { api } = await import('@/shared/api/apiClient');
    let resolve: (v: unknown) => void = () => {};
    vi.mocked(api.get).mockReturnValue(new Promise((r) => (resolve = r)) as never);

    render(
      <QueryClientProvider client={client}>
        <ReviewTable reviews={[review]} onView={vi.fn()} />
      </QueryClientProvider>
    );
    expect(screen.getByText('u-1')).toBeInTheDocument();

    await act(async () => {
      resolve({
        data: { users: [{ id: 'u-1', displayName: 'Ada Lovelace', email: 'a@x' }], teams: [] },
      });
    });
    expect(await screen.findByText('Ada Lovelace')).toBeInTheDocument();
    expect(client.getQueryData(reviewCustomKeys.directory())).toBeTruthy();
  });
});
