/**
 * DetailsPanel — the review's status is visible in the workspace.
 *
 * Once a review is decided the decision controls are removed, and this badge is the only
 * place the outcome shows; before it, a reopened approved review gave no outcome at all.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('../../../api', () => ({
  useReviewQueues: () => ({ data: [{ queueId: 'general', name: 'General' }] }),
}));
vi.mock('../../../hooks/useUserLabels', () => ({
  useUserLabels: () => ({ resolveUser: (id: string) => id, resolveTeam: (id: string) => id }),
}));

import { DetailsPanel } from '../DetailsPanel';
import type { Review } from '../../../types/review';

const review = (status: string) =>
  ({
    reviewId: 'rev-1',
    status,
    priority: 'normal',
    assignees: ['u-1'],
    teamId: null,
    createdBy: 'u-2',
    createdByType: 'user',
    instructions: '',
  }) as unknown as Review;

describe('DetailsPanel — status', () => {
  it.each([
    ['approved', 'Approved'],
    ['rejected', 'Rejected'],
    ['changes_requested', 'Changes Requested'],
  ])('shows the %s status', (status, label) => {
    render(<DetailsPanel review={review(status)} reviewType={null} />);
    expect(screen.getByTestId('review-status')).toHaveTextContent(label);
  });
});
