import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DuplicateReviewPage } from '../DuplicateReviewPage';
import {
  useDuplicateReviewDetail,
  useDuplicateReviewList,
  useResolveDuplicateReview,
} from '../../api';
import type { DuplicateReviewCandidate } from '../../types';

// The i18n `t` returns the key so assertions can target stable keys, not copy.
vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="#link">{children}</a>,
}));

vi.mock('../../api', () => ({
  useDuplicateReviewList: vi.fn(),
  useDuplicateReviewDetail: vi.fn(),
  useResolveDuplicateReview: vi.fn(),
}));

const mockList = vi.mocked(useDuplicateReviewList);
const mockDetail = vi.mocked(useDuplicateReviewDetail);
const mockResolve = vi.mocked(useResolveDuplicateReview);

function candidate(overrides: Partial<DuplicateReviewCandidate> = {}): DuplicateReviewCandidate {
  return {
    candidateId: 'drc-1',
    status: 'pending',
    scope: 'same_connector',
    connectorId: 'conn-1',
    provider: 's3',
    candidateUri: 's3://bucket/path/file.mp4',
    contentHash: 'deadbeef',
    checksumAlgorithm: 'CRC64NVME',
    canonicalAssetId: 'ast-canon',
    canonicalSk: 'REP#rep-1#COMP#comp-1',
    ...overrides,
  };
}

function setup(scope: DuplicateReviewCandidate['scope']) {
  const cand = candidate({ scope });
  // @ts-expect-error partial query-result shape is sufficient for the component under test
  mockList.mockReturnValue({ data: [cand], isLoading: false });
  // @ts-expect-error partial query-result shape is sufficient for the component under test
  mockDetail.mockReturnValue({ data: cand, isLoading: false, isError: false });
}

describe('DuplicateReviewPage', () => {
  const mutate = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    // @ts-expect-error partial mutation-result shape is sufficient for the component under test
    mockResolve.mockReturnValue({ mutate, isPending: false });
  });

  it('offers within-connector merge for a same-connector candidate', () => {
    setup('same_connector');
    render(<DuplicateReviewPage />);
    expect(screen.getByText('DUPLICATE_REVIEW.ACTIONS.MERGE')).toBeInTheDocument();
    expect(screen.getByText('DUPLICATE_REVIEW.ACTIONS.CONFIRM_LINK')).toBeInTheDocument();
  });

  it('never offers within-connector merge for a cross-connector candidate', () => {
    setup('cross_connector');
    render(<DuplicateReviewPage />);
    // The guardrail: merge must never render for a cross-connector match.
    expect(screen.queryByText('DUPLICATE_REVIEW.ACTIONS.MERGE')).not.toBeInTheDocument();
    // The other three outcomes remain available.
    expect(screen.getByText('DUPLICATE_REVIEW.ACTIONS.CONFIRM_LINK')).toBeInTheDocument();
    expect(screen.getByText('DUPLICATE_REVIEW.ACTIONS.KEEP_INDEPENDENT')).toBeInTheDocument();
    expect(screen.getByText('DUPLICATE_REVIEW.ACTIONS.DISCARD')).toBeInTheDocument();
  });

  it('resolves a candidate with the chosen action', async () => {
    setup('same_connector');
    render(<DuplicateReviewPage />);
    await userEvent.click(screen.getByText('DUPLICATE_REVIEW.ACTIONS.CONFIRM_LINK'));
    expect(mutate).toHaveBeenCalledWith(
      expect.objectContaining({ candidateId: 'drc-1', action: 'confirm_link' })
    );
  });

  it('shows the checksum-match callout', () => {
    setup('cross_connector');
    render(<DuplicateReviewPage />);
    expect(screen.getByText('DUPLICATE_REVIEW.CHECKSUM.MATCH')).toBeInTheDocument();
    // The shared content hash is the match evidence (shown in the callout + per-side rows).
    expect(screen.getAllByText('deadbeef').length).toBeGreaterThan(0);
  });
});
