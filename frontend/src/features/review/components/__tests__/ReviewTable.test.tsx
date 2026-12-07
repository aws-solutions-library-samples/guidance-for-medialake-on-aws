import { refKey } from '@/shared/types/ref';
import { render as rtlRender, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ReactElement } from 'react';
import { ReviewTable } from '../ReviewTable';
import type { Review } from '../../types/review';

/** ReviewTable resolves user/team labels via TanStack Query hooks. */
function render(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return rtlRender(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function makeReview(overrides: Partial<Review> = {}): Review {
  return {
    reviewId: 'rev-1',
    tenantId: 't-1',
    title: 'Launch video',
    mode: 'single',
    status: 'pending',
    priority: 'high',
    typeId: 'general',
    assets: [],
    subjectStates: {},
    queueId: 'general',
    assignees: ['Dana'],
    completionRequirement: 'any',
    mentionedUsers: [],
    instructions: 'Q3 promo edit',
    dueAt: '2026-07-01',
    timeoutAt: null,
    timeoutAction: 'fail',
    slaHours: 24,
    revisionCycle: 0,
    checklist: [],
    version: 1,
    createdBy: 'sam',
    createdByType: 'user',
    isOverdue: false,
    hasSegments: false,
    createdAt: '2026-06-01',
    updatedAt: '2026-06-01',
    ...overrides,
  };
}

describe('ReviewTable (data-grid, API data)', () => {
  it('renders API-backed review rows in a grid', () => {
    render(<ReviewTable reviews={[makeReview()]} onView={vi.fn()} />);
    expect(screen.getByRole('grid')).toBeInTheDocument();
    expect(screen.getByText('Launch video')).toBeInTheDocument();
  });

  it('renders a per-segment decision chip for each segment', () => {
    const seg = (startS: number) =>
      ({
        ref: {
          kind: 'asset_segment',
          assetId: 'a1',
          extent: {
            kind: 'time_range',
            timeRange: { start_time: { value: startS, rate: 1 }, duration: { value: 1, rate: 1 } },
          },
        },
        label: `s${startS}`,
      }) as const;
    const subjects = [seg(1), seg(2), seg(3)];
    const review = makeReview({
      hasSegments: true,
      assets: [{ assetId: 'a1', role: 'primary', subjects }],
      // The API omits undecided subjects; the chip row restores them.
      subjectStates: {
        [refKey(subjects[0].ref)]: { decision: 'approved' },
        [refKey(subjects[1].ref)]: { decision: 'rejected' },
      },
    });
    render(<ReviewTable reviews={[review]} onView={vi.fn()} />);
    // Chips render the raw i18n keys under the test i18n (or resolved labels).
    expect(screen.getByText(/SEGMENT_DECISION\.APPROVED|Approved/)).toBeInTheDocument();
    expect(screen.getByText(/SEGMENT_DECISION\.REJECTED|Rejected/)).toBeInTheDocument();
    expect(screen.getByText(/SEGMENT_DECISION\.UNDECIDED|Undecided/)).toBeInTheDocument();
  });

  it('fires the view row action', async () => {
    const onView = vi.fn();
    const review = makeReview();
    render(<ReviewTable reviews={[review]} onView={onView} />);
    await userEvent.click(screen.getByRole('button', { name: 'View details' }));
    // The grid passes the display row (review + resolved `assigneesLabel`).
    expect(onView).toHaveBeenCalledWith(expect.objectContaining({ reviewId: review.reviewId }));
  });

  it('renders the empty state when there are no reviews', () => {
    render(<ReviewTable reviews={[]} onView={vi.fn()} />);
    expect(screen.queryByRole('grid')).toBeNull();
    expect(screen.getByRole('status')).toBeInTheDocument();
  });
});
