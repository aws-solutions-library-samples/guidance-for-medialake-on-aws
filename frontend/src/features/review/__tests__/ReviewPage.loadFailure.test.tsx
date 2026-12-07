/**
 * ReviewPage — a failed queue read is an error, not an empty queue.
 *
 * During an outage the page used to fall through to "No reviews found matching your
 * criteria.", telling a reviewer there was no work. It now says the load failed and offers
 * Retry. The child panels are stubbed; what is under test is which state the page renders.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/features/duplicate-review', () => ({
  useDuplicateReviewList: () => ({ data: [] }),
}));
vi.mock('../components/QueueSidebar', () => ({ QueueSidebar: () => null }));
vi.mock('../components/ReviewFilters', () => ({ ReviewFilters: () => null }));
vi.mock('../components/ReviewStatsCards', () => ({ ReviewStatsCards: () => null }));
vi.mock('../components/ReviewTable', () => ({
  ReviewTable: ({ reviews }: { reviews: unknown[] }) => (
    <div data-testid="table">{reviews.length}</div>
  ),
}));

const queue = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
// The page opens on the My Reviews filter, so the filter listing is the one under test.
vi.mock('../api', () => ({
  useReviewQueues: () => ({ data: [], isLoading: false }),
  useReviewFiltersList: () => ({ data: [], isLoading: false }),
  useReviewTypes: () => ({ data: [] }),
  useNextReview: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useQueueReviews: () => ({ data: undefined, isLoading: false }),
  useFilterReviews: () => queue.current,
  useRequestedByMeReviews: () => ({ data: undefined, isLoading: false }),
}));

import { ReviewPage } from '../ReviewPage';

const listState = (overrides: Record<string, unknown>) => ({
  data: undefined,
  isLoading: false,
  isError: false,
  isFetching: false,
  hasNextPage: false,
  refetch: vi.fn(),
  ...overrides,
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe('ReviewPage — queue load failure', () => {
  it('shows an error with Retry instead of the empty state', async () => {
    const refetch = vi.fn();
    queue.current = listState({ isError: true, refetch });
    render(<ReviewPage />);

    expect(screen.getByRole('alert')).toHaveTextContent('Couldn’t load reviews.');
    expect(screen.queryByText('No reviews found matching your criteria.')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(refetch).toHaveBeenCalled();
  });

  it('still shows the empty state when the queue loaded with no reviews', () => {
    queue.current = listState({ data: { items: [], summary: null } });
    render(<ReviewPage />);
    expect(screen.getByText('No reviews found matching your criteria.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps rows already on screen when a background refetch fails', () => {
    queue.current = listState({
      isError: true,
      data: { items: [{ reviewId: 'r-1' }], summary: null },
    });
    render(<ReviewPage />);
    expect(screen.getByTestId('table')).toHaveTextContent('1');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
