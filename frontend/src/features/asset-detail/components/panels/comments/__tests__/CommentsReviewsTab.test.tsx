/**
 * CommentsReviewsTab — Component Tests.
 *
 * Chip filtering over honest empty shells, the gating disclaimer, no fetches.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, render, renderHook, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
const data = vi.hoisted(() => ({ comments: [] as unknown[], reviews: [] as unknown[] }));

vi.mock('@/features/comments/api/commentHooks', () => ({
  useComments: () => ({ data: data.comments, isLoading: false, error: null }),
}));
vi.mock('@/features/review', () => ({
  useReviews: () => ({ data: data.reviews, isLoading: false, error: null }),
}));
const panel = vi.hoisted(() => ({ focusedSegment: undefined as unknown }));
vi.mock('@/features/comments', () => ({
  CommentsPanel: (props: { focusedSegment?: unknown }) => {
    panel.focusedSegment = props.focusedSegment;
    return <div data-testid="comments-section" />;
  },
}));
vi.mock('@/features/review/components/request', () => ({
  AssetReviewTimeline: () => null,
  RequestReviewDialog: () => null,
}));

import { CommentsReviewsTab } from '../CommentsReviewsTab';
import { useAssetDetailActions } from '@/features/asset-detail/store/assetDetailStore';
import { parseExtentParam } from '@/shared/types/ref';
import type { Asset } from '../../../../types';

const asset = {
  assetId: 'asset-1',
  type: 'video',
  createdBy: 'user-1',
} as unknown as Asset;

afterEach(() => {
  cleanup();
  data.comments = [];
  data.reviews = [];
});

describe('CommentsReviewsTab', () => {
  it('renders both empty shells + the gating note on All', () => {
    render(<CommentsReviewsTab />);
    expect(screen.getByTestId('comments-empty')).toBeInTheDocument();
    expect(screen.getByTestId('reviews-empty')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.SHELL.COMMENTS.GATING_INFO')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.SHELL.COMMENTS.GATING_NOTE')).toBeInTheDocument();
    // Deferral notes — never mock threads.
    expect(screen.getByText('DETAIL.SHELL.COMMENTS.COMMENTS_DEFERRED')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.SHELL.COMMENTS.REVIEWS_DEFERRED')).toBeInTheDocument();
  });

  it('hides filtering controls when both sections are known empty', () => {
    render(<CommentsReviewsTab />);

    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'DETAIL.SHELL.COMMENTS.CHIP_ALL' })).toBeNull();
    expect(screen.getByTestId('comments-empty')).toBeInTheDocument();
    expect(screen.getByTestId('reviews-empty')).toBeInTheDocument();
  });

  it('ignores stale filters when an asset becomes known empty and hides the toolbar', async () => {
    data.comments = [{ id: 'comment-1' }];
    const { rerender } = render(<CommentsReviewsTab asset={asset} />);

    await userEvent.click(
      screen.getByRole('button', { name: 'DETAIL.SHELL.COMMENTS.CHIP_COMMENTS' })
    );
    data.comments = [];
    rerender(<CommentsReviewsTab asset={{ ...asset }} />);

    expect(screen.queryByRole('textbox')).toBeNull();
    expect(screen.getByTestId('comments-section')).toBeInTheDocument();
    expect(screen.getByTestId('reviews-section')).toBeInTheDocument();
    expect(screen.queryByTestId('comments-no-matches')).toBeNull();
  });

  it('comments on exactly the linked extent, not one rebuilt from rounded milliseconds', () => {
    // 12.26 + 4.75 s is 17009.999… ms in floats; a rebuilt extent would key differently.
    const extent = parseExtentParam('t:12.26-17.01')!;
    const actions = renderHook(() => useAssetDetailActions()).result.current;
    act(() =>
      actions.setDeepLinkSegment(
        {
          assetId: 'asset-1',
          refKey: 'k',
          kind: 'time_range',
          extent,
          startMs: 12260,
          endMs: 17009,
        },
        null
      )
    );
    render(<CommentsReviewsTab asset={asset} />);
    expect(panel.focusedSegment).toEqual({ kind: 'asset_segment', assetId: 'asset-1', extent });
    act(() => actions.setDeepLinkSegment(null, null));
  });
});
