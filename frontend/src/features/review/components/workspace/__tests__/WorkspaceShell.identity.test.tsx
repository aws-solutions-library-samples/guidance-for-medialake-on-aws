/**
 * WorkspaceShell identity branching.
 *
 * The shell now forks in four places on `review.purpose`: the centre pane, the annotation
 * toolbar, the third tab, and the decision surface. This file pins BOTH sides of that fork —
 * a generic review has to keep rendering exactly as it did before the feature existed, and
 * an identity review has to swap every one of the four. The generic assertions matter as
 * much as the identity ones: the fork's failure mode is not "identity looks wrong", it is
 * "every review in the product grew an identity panel".
 *
 * The child panels are stubbed. What is under test is which surface the shell chooses, not
 * what each surface renders — those have their own files.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));
vi.mock('@/features/asset-detail/api/playback', () => ({
  useAssetPlayback: () => ({ data: { url: 'https://media.test/a.mp4', format: 'mp4' } }),
}));
vi.mock('../../../api', () => ({
  useReviewTypes: () => ({ data: [] }),
  useAnnotations: () => ({ data: [], isLoading: false }),
  useCreateAnnotation: () => ({ mutate: vi.fn() }),
  useNextReview: () => ({ mutateAsync: vi.fn().mockResolvedValue(null), isPending: false }),
  useResubmitReview: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateChecklist: () => ({ mutate: vi.fn() }),
}));
vi.mock('../../viewers/registry', () => ({
  resolveViewer: () =>
    function StubViewer() {
      return <div data-testid="viewer" />;
    },
}));
vi.mock('../../annotations', () => ({
  AnnotationOverlay: () => <div data-testid="overlay" />,
  AnnotationToolbar: () => <div data-testid="toolbar" />,
  AnnotationPanel: () => <div data-testid="conversation" />,
}));
vi.mock('../ComparisonViewers', () => ({
  ComparisonViewers: ({ labels }: { labels?: string[] }) => (
    <div data-testid="comparison">{(labels ?? []).join(' vs ')}</div>
  ),
}));
vi.mock('../DetailsPanel', () => ({ DetailsPanel: () => <div data-testid="details" /> }));
vi.mock('../ChecklistPanel', () => ({ ChecklistPanel: () => <div data-testid="checklist" /> }));
vi.mock('../RevisionHistoryPanel', () => ({
  RevisionHistoryPanel: () => <div data-testid="history" />,
}));
vi.mock('../SegmentRail', () => ({ SegmentRail: () => <div data-testid="rail" /> }));
vi.mock('../DecisionPanel', () => ({ DecisionPanel: () => <div data-testid="decision" /> }));
vi.mock('../ClaimBar', () => ({ ClaimBar: () => null }));
vi.mock('../IdentityDecisionPanel', () => ({
  IdentityDecisionPanel: ({ prefilledEntityId }: { prefilledEntityId?: string | null }) => (
    <div data-testid="identity-decision">{prefilledEntityId ?? ''}</div>
  ),
}));
vi.mock('../IdentityCandidatePanel', () => ({
  IdentityCandidatePanel: ({ onUseMatch }: { onUseMatch: (m: unknown) => void }) => (
    <button data-testid="candidates" onClick={() => onUseMatch({ entityId: 'e-picked' })}>
      use
    </button>
  ),
}));

import { WorkspaceShell } from '../WorkspaceShell';
import { workspaceStore } from '../../../stores/workspaceStore';
import type { Review } from '../../../types/review';

const review = (overrides: Partial<Review> = {}): Review =>
  ({
    reviewId: 'rev-1',
    tenantId: 't-1',
    title: 'A review',
    mode: 'single',
    status: 'in_progress',
    priority: 'normal',
    typeId: 'general',
    assets: [{ assetId: 'a-1', role: 'primary', type: 'video/mp4', subjects: [] }],
    subjectStates: {},
    queueId: 'general',
    assignees: ['u-me'],
    teamId: null,
    completionRequirement: 'any',
    mentionedUsers: [],
    instructions: '',
    revisionCycle: 0,
    checklist: [],
    decisions: [],
    version: 1,
    createdBy: 'u-requester',
    createdByType: 'user',
    hasSegments: false,
    createdAt: '',
    updatedAt: '',
    ...overrides,
  }) as unknown as Review;

const namingReview = () =>
  review({
    purpose: 'identity.naming',
    identityNaming: {
      candidate: { clusterId: 'c-1' },
      occurrences: [],
      rankedMatches: [],
    },
  } as unknown as Partial<Review>);

const mergeReview = () =>
  review({
    purpose: 'identity.merge',
    assets: [
      { assetId: 'a-1', role: 'primary', type: 'video/mp4', subjects: [] },
      { assetId: 'a-2', role: 'reference', type: 'image/jpeg', subjects: [] },
    ],
    identityMerge: {
      leftEntityId: 'e-left',
      rightEntityId: 'e-right',
      evidence: { left: { name: 'Ada' }, right: { name: 'Grace' } },
    },
  } as unknown as Partial<Review>);

beforeEach(() => {
  vi.clearAllMocks();
  workspaceStore.getState().actions.reset();
});

describe('WorkspaceShell — a generic review is untouched', () => {
  it('keeps the checklist tab, the generic decision panel and the annotation toolbar', () => {
    render(<WorkspaceShell review={review()} />);
    expect(screen.getByRole('tab', { name: 'Checklist' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'Identity' })).not.toBeInTheDocument();
    expect(screen.getByTestId('decision')).toBeInTheDocument();
    expect(screen.queryByTestId('identity-decision')).not.toBeInTheDocument();
    expect(screen.getByTestId('toolbar')).toBeInTheDocument();
    expect(screen.queryByTestId('comparison')).not.toBeInTheDocument();
  });

  it('falls back to details when a stale persisted tab names the identity panel', () => {
    // A reviewer who last looked at an identity review must not land on a blank pane.
    workspaceStore.getState().actions.setActivePanel('identity');
    render(<WorkspaceShell review={review()} />);
    expect(screen.getByRole('tab', { name: 'Details', selected: true })).toBeInTheDocument();
    expect(screen.getByTestId('details')).toBeInTheDocument();
  });
});

describe('WorkspaceShell — decision surface is stable', () => {
  it('still renders the decision panel for the requester (controls are disabled there)', () => {
    render(<WorkspaceShell review={review({ createdBy: 'u-me' })} />);
    expect(screen.getByTestId('decision')).toBeInTheDocument();
  });
});

describe('WorkspaceShell — a naming review swaps its surfaces', () => {
  it('replaces the checklist tab with identity and the decision panel with the identity one', () => {
    render(<WorkspaceShell review={namingReview()} />);
    expect(screen.getByRole('tab', { name: 'Identity' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'Checklist' })).not.toBeInTheDocument();
    expect(screen.getByTestId('identity-decision')).toBeInTheDocument();
    expect(screen.queryByTestId('decision')).not.toBeInTheDocument();
  });

  it('shows the candidate panel on the identity tab', () => {
    workspaceStore.getState().actions.setActivePanel('identity');
    render(<WorkspaceShell review={namingReview()} />);
    expect(screen.getByTestId('candidates')).toBeInTheDocument();
    expect(screen.queryByTestId('checklist')).not.toBeInTheDocument();
  });

  it('routes a stale checklist tab to identity rather than to a missing panel', () => {
    workspaceStore.getState().actions.setActivePanel('checklist');
    render(<WorkspaceShell review={namingReview()} />);
    expect(screen.getByRole('tab', { name: 'Identity', selected: true })).toBeInTheDocument();
    expect(screen.getByTestId('candidates')).toBeInTheDocument();
  });

  it('keeps the single-viewer centre and its toolbar', () => {
    render(<WorkspaceShell review={namingReview()} />);
    expect(screen.getByTestId('toolbar')).toBeInTheDocument();
    expect(screen.queryByTestId('comparison')).not.toBeInTheDocument();
  });

  it('fills the decision form from a picked match instead of submitting it', async () => {
    workspaceStore.getState().actions.setActivePanel('identity');
    render(<WorkspaceShell review={namingReview()} />);
    await userEvent.click(screen.getByTestId('candidates'));
    expect(screen.getByTestId('identity-decision')).toHaveTextContent('e-picked');
  });
});

describe('WorkspaceShell — a merge review compares two panes', () => {
  it('swaps the centre for the comparison layout, labelled with both people', () => {
    render(<WorkspaceShell review={mergeReview()} />);
    expect(screen.getByTestId('comparison')).toHaveTextContent('Ada vs Grace');
    expect(screen.queryByTestId('viewer')).not.toBeInTheDocument();
  });

  it('withholds the annotation toolbar, which has no unambiguous target', () => {
    render(<WorkspaceShell review={mergeReview()} />);
    expect(screen.queryByTestId('toolbar')).not.toBeInTheDocument();
  });

  it('states what is being compared instead of a third evidence gallery', () => {
    workspaceStore.getState().actions.setActivePanel('identity');
    render(<WorkspaceShell review={mergeReview()} />);
    expect(screen.queryByTestId('candidates')).not.toBeInTheDocument();
    expect(screen.getByText(/Compare the two people side by side/i)).toBeInTheDocument();
  });

  it('still uses the identity decision surface', () => {
    render(<WorkspaceShell review={mergeReview()} />);
    expect(screen.getByTestId('identity-decision')).toBeInTheDocument();
    expect(screen.queryByTestId('decision')).not.toBeInTheDocument();
  });
});
