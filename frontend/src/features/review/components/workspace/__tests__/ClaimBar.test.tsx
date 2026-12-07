/**
 * ClaimBar — the claim states of a review and the heartbeat that keeps a claim alive.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${JSON.stringify(params)}` : key,
    i18n: { language: 'en' },
  }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'me' }) }));
const claimMutate = vi.fn();
const releaseMutate = vi.fn();
vi.mock('../../../api', () => ({
  useClaimReview: () => ({ mutate: claimMutate, isPending: false }),
  useReleaseReview: () => ({ mutate: releaseMutate, isPending: false }),
  useReviewQueues: () => ({ data: [{ queueId: 'identity', name: 'Identity' }] }),
}));
vi.mock('../../../hooks/useUserLabels', () => ({
  useUserLabels: () => ({ resolveUser: (id: string) => `name:${id}` }),
}));
vi.mock('../../../hooks/useCapabilityReason', () => ({ useCapabilityReason: () => () => null }));

import { ClaimBar } from '../ClaimBar';
import { CLAIM_HEARTBEAT_MS } from '../../../utils/queues';
import type { Review } from '../../../types/review';

const FUTURE = '2999-01-01T00:00:00Z';

function review(overrides: Partial<Review> = {}): Review {
  return {
    reviewId: 'rev-1',
    queueId: 'identity',
    assignees: [],
    unassigned: true,
    claim: null,
    viewer: {
      decide: { allowed: true, reason: null },
      annotate: { allowed: true, reason: null },
      skip: { allowed: true, reason: null },
      reassign: { allowed: true, reason: null },
      claim: { allowed: true, reason: null },
      release: { allowed: false, reason: 'not_assigned' },
    },
    ...overrides,
  } as Review;
}

beforeEach(() => {
  claimMutate.mockReset();
  releaseMutate.mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('ClaimBar', () => {
  it('offers to take a review waiting in its queue', async () => {
    render(<ClaimBar review={review()} />);
    expect(screen.getByText(/CLAIM.WAITING.*Identity/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'CLAIM.CLAIM' }));
    expect(claimMutate).toHaveBeenCalledWith('rev-1', expect.anything());
  });

  it('says who holds a review someone else claimed, with no controls', () => {
    render(
      <ClaimBar
        review={review({
          unassigned: false,
          assignees: ['other'],
          claim: { userId: 'other', expiresAt: FUTURE },
        })}
      />
    );
    expect(screen.getByText(/CLAIM.OTHERS.*name:other/)).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('lets the holder give it back, and renews the claim while the page is open', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <ClaimBar
        review={review({
          unassigned: false,
          assignees: ['me'],
          claim: { userId: 'me', expiresAt: FUTURE },
          viewer: {
            ...review().viewer!,
            release: { allowed: true, reason: null },
          },
        })}
      />
    );
    expect(screen.getByText(/CLAIM.YOURS/)).toBeInTheDocument();
    expect(claimMutate).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(CLAIM_HEARTBEAT_MS);
    });
    expect(claimMutate).toHaveBeenCalledTimes(1);
    expect(claimMutate).toHaveBeenCalledWith('rev-1', expect.anything());
    await userEvent.click(screen.getByRole('button', { name: 'CLAIM.RELEASE' }));
    expect(releaseMutate).toHaveBeenCalledWith('rev-1', expect.anything());
  });

  it('does not renew a closed review', () => {
    vi.useFakeTimers();
    render(
      <ClaimBar
        frozen
        review={review({
          unassigned: false,
          assignees: ['me'],
          claim: { userId: 'me', expiresAt: FUTURE },
        })}
      />
    );
    act(() => {
      vi.advanceTimersByTime(CLAIM_HEARTBEAT_MS * 3);
    });
    expect(claimMutate).not.toHaveBeenCalled();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('warns when an overdue review has nobody to pick it up', () => {
    render(<ClaimBar review={review({ needsStaffing: true })} />);
    expect(screen.getByText(/CLAIM.NEEDS_STAFFING/)).toBeInTheDocument();
  });

  it('renders nothing for an assigned review with no claim', () => {
    const { container } = render(
      <ClaimBar review={review({ unassigned: false, assignees: ['u2'] })} />
    );
    expect(container).toBeEmptyDOMElement();
  });
});
