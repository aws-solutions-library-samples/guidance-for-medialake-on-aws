/**
 * DecisionPanel tests.
 *
 * Covers: the running per-segment aggregate preview, checklist gating
 * disabling approve/request_changes, a fresh Idempotency-Key on every
 * decision call, and 409 → refresh + informative toast.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

const { toastError } = vi.hoisted(() => ({ toastError: vi.fn() }));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { error: toastError, success: vi.fn(), warning: vi.fn() } };
});

import { api } from '@/shared/api/apiClient';
import { ApiError } from '@/shared/api';
import { DecisionPanel } from '../DecisionPanel';
import type { Review, ReviewType } from '../../../types/review';
import { refKey } from '@/shared/types/ref';

const subjectAt = (label: string, startMs: number) => ({
  label,
  ref: {
    kind: 'asset_segment' as const,
    assetId: 'a1',
    extent: {
      kind: 'time_range' as const,
      timeRange: {
        start_time: { value: startMs, rate: 1000 },
        duration: { value: 1000, rate: 1000 },
      },
    },
  },
});
const S1 = subjectAt('Intro', 0);
const S2 = subjectAt('Body', 1000);

let queryClient: QueryClient;
function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children);
}

const segmentedReview = (): Review =>
  ({
    reviewId: 'rev-1',
    tenantId: 't-1',
    title: 'Ep 1',
    mode: 'single',
    status: 'in_progress',
    priority: 'high',
    typeId: 'general',
    assets: [
      {
        assetId: 'a1',
        role: 'primary',
        type: 'video/mp4',
        subjects: [S1, S2],
      },
    ],
    subjectStates: {
      [refKey(S1.ref)]: { decision: 'approved' },
      [refKey(S2.ref)]: { decision: 'rejected' },
    },
    queueId: 'general',
    assignees: ['me'],
    completionRequirement: 'any',
    mentionedUsers: [],
    instructions: '',
    revisionCycle: 0,
    checklist: [],
    version: 1,
    createdBy: 'sam',
    createdByType: 'user',
    hasSegments: true,
    createdAt: '',
    updatedAt: '',
  }) as unknown as Review;

const reviewType = (overrides: Partial<ReviewType> = {}): ReviewType =>
  ({
    typeId: 'general',
    name: 'General',
    description: '',
    defaultSlaHours: 24,
    defaultPriority: 'normal',
    allowedDecisions: ['approve', 'reject', 'request_changes'],
    requiresChecklist: false,
    checklistItems: [],
    maxRevisionCycles: 3,
    isSystem: false,
    isActive: true,
    createdAt: '',
    updatedAt: '',
    ...overrides,
  }) as unknown as ReviewType;

beforeEach(() => {
  vi.clearAllMocks();
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

describe('DecisionPanel — aggregate preview', () => {
  it('previews partially_approved for a mixed segment set', () => {
    render(
      <DecisionPanel
        review={segmentedReview()}
        reviewType={reviewType()}
        checklist={[]}
        activeSegmentId={refKey(S1.ref)}
      />,
      { wrapper }
    );
    // "Will finalize as: Partially Approved"
    expect(screen.getByText(/Partially Approved/i)).toBeInTheDocument();
  });
});

describe('DecisionPanel — Idempotency-Key', () => {
  it('sends a fresh Idempotency-Key header on a per-segment decision', async () => {
    vi.mocked(api.post).mockResolvedValue({
      reviewId: 'rev-1',
      status: 'in_progress',
      finalized: false,
    });
    render(
      <DecisionPanel
        review={segmentedReview()}
        reviewType={reviewType()}
        checklist={[]}
        activeSegmentId={refKey(S1.ref)}
      />,
      { wrapper }
    );
    await userEvent.click(screen.getAllByRole('button', { name: /Approve/i })[0]);
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    const [, body, options] = vi.mocked(api.post).mock.calls[0];
    expect(body).toMatchObject({ decision: 'approve', subjectKey: refKey(S1.ref) });
    const key = (options as { headers?: Record<string, string> })?.headers?.['Idempotency-Key'];
    expect(key).toBeTruthy();
  });
});

describe('DecisionPanel — 409 handling', () => {
  it('shows an informative toast on REVIEW_ALREADY_DECIDED (409)', async () => {
    vi.mocked(api.post).mockRejectedValue(
      new ApiError({
        status: 409,
        error: { message: 'Already decided', code: 'CONFLICT', correlationId: 'x' },
      } as never)
    );
    const onDecided = vi.fn();
    render(
      <DecisionPanel
        review={segmentedReview()}
        reviewType={reviewType()}
        checklist={[]}
        activeSegmentId={refKey(S1.ref)}
        onDecided={onDecided}
      />,
      { wrapper }
    );
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    await userEvent.click(screen.getAllByRole('button', { name: /Approve/i })[0]);
    await waitFor(() => expect(toastError).toHaveBeenCalled());
    // Stays on this review and refetches it, so the reviewer sees the recorded outcome
    // instead of being moved to a different review.
    expect(onDecided).not.toHaveBeenCalled();
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['reviews', 'detail', 'rev-1'] });
  });
});

describe('DecisionPanel — decision error messages', () => {
  const reject = (status: number, code: string) =>
    vi
      .mocked(api.post)
      .mockRejectedValue(
        new ApiError({ status, error: { message: 'x', code, correlationId: 'x' } } as never)
      );
  const renderSegmented = () =>
    render(
      <DecisionPanel
        review={segmentedReview()}
        reviewType={reviewType()}
        checklist={[]}
        activeSegmentId={refKey(S1.ref)}
      />,
      { wrapper }
    );

  it('explains a self-review refusal (422 SELF_REVIEW_FORBIDDEN)', async () => {
    reject(422, 'SELF_REVIEW_FORBIDDEN');
    renderSegmented();
    await userEvent.click(screen.getAllByRole('button', { name: /Approve/i })[0]);
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(expect.stringMatching(/requested it or own/i))
    );
  });

  it('explains a non-assignee refusal (403 NOT_ASSIGNED)', async () => {
    reject(403, 'NOT_ASSIGNED');
    renderSegmented();
    await userEvent.click(screen.getAllByRole('button', { name: /Approve/i })[0]);
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(expect.stringMatching(/Only assigned reviewers/i))
    );
  });

  it('says notes are kept on a server failure', async () => {
    reject(503, 'SERVICE_UNAVAILABLE');
    renderSegmented();
    await userEvent.click(screen.getAllByRole('button', { name: /Approve/i })[0]);
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(expect.stringMatching(/notes are kept/i))
    );
  });
});

describe('DecisionPanel — checklist gating', () => {
  it('disables approve when required checklist items are unmet', () => {
    const rt = reviewType({
      requiresChecklist: true,
      checklistItems: [{ id: 'c1', label: 'Legal', description: '', required: true }],
    });
    // Segmentless so the whole-review Approve button is present.
    const review = {
      ...segmentedReview(),
      assets: [{ assetId: 'a1', role: 'primary', subjects: [] }],
      hasSegments: false,
    } as unknown as Review;
    render(
      <DecisionPanel review={review} reviewType={rt} checklist={[]} activeSegmentId={null} />,
      { wrapper }
    );
    const approve = screen.getByRole('button', { name: /Approve/i });
    expect(approve).toBeDisabled();
    expect(screen.getByText(/Complete the required checklist items/i)).toBeInTheDocument();
  });
});

describe('DecisionPanel — viewer capabilities (disabled with a reason)', () => {
  const wholeReview = (viewer: Review['viewer']) =>
    ({
      ...segmentedReview(),
      assets: [{ assetId: 'a1', role: 'primary', subjects: [] }],
      hasSegments: false,
      viewer,
    }) as unknown as Review;
  const no = (reason: string) => ({ allowed: false, reason }) as never;
  const yes = { allowed: true, reason: null };

  it('keeps every control visible but disabled, and says why', () => {
    render(
      <DecisionPanel
        review={wholeReview({
          decide: no('requester'),
          annotate: yes,
          skip: no('not_assigned'),
          reassign: yes,
          claim: yes,
          release: yes,
        })}
        reviewType={reviewType()}
        checklist={[]}
        activeSegmentId={null}
      />,
      { wrapper }
    );
    for (const name of [/Approve/i, /Reject/i, /Request Changes/i, /^Skip$/i]) {
      expect(screen.getByRole('button', { name })).toBeDisabled();
    }
    expect(screen.getByRole('button', { name: /Reassign/i })).toBeEnabled();
    expect(screen.getByTestId('decide-reason')).toHaveTextContent(
      'You requested this review, so someone else has to decide it.'
    );
    // The disabled control's wrapper is focusable and named with the reason (tooltip host).
    expect(screen.getAllByLabelText('Only assigned reviewers can do this.')[0]).toHaveAttribute(
      'tabindex',
      '0'
    );
  });

  it('shows the reason in a tooltip when the disabled control is focused', async () => {
    render(
      <DecisionPanel
        review={wholeReview({
          decide: no('requester'),
          annotate: yes,
          skip: yes,
          reassign: yes,
          claim: yes,
          release: yes,
        })}
        reviewType={reviewType()}
        checklist={[]}
        activeSegmentId={null}
      />,
      { wrapper }
    );
    // One focus stop explains the whole group of decision buttons.
    const groups = screen.getAllByRole('group', {
      name: 'You requested this review, so someone else has to decide it.',
    });
    expect(groups).toHaveLength(1);
    await userEvent.tab();
    expect(groups[0]).toHaveFocus();
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'You requested this review, so someone else has to decide it.'
    );
  });

  it('enables decisions when the server allows them', () => {
    render(
      <DecisionPanel
        review={wholeReview({
          decide: yes,
          annotate: yes,
          skip: yes,
          reassign: yes,
          claim: yes,
          release: yes,
        })}
        reviewType={reviewType()}
        checklist={[]}
        activeSegmentId={null}
      />,
      { wrapper }
    );
    expect(screen.getByRole('button', { name: /Approve/i })).toBeEnabled();
    expect(screen.queryByTestId('decide-reason')).not.toBeInTheDocument();
  });
});
