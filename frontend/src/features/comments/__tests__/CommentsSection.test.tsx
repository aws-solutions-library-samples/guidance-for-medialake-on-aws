/**
 * CommentsSection — component tests.
 *
 * Verifies: threads render with author + relative time, bodies render as escaped
 * text (no HTML injection), the composer posts a root comment, and the
 * empty state shows when there are no comments.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import type { Comment } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: { count?: number }) => (opts ? `${key}:${opts.count}` : key),
  }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me', tenantId: 't1' }) }));
vi.mock('@/authorization/hooks', () => ({ usePermission: () => ({ hasScope: () => false }) }));
vi.mock('@/shared/hooks/useUserLabels', () => ({
  useUserLabels: () => ({ resolveUser: (id: string) => (id === 'u-me' ? 'Me User' : 'Jane Doe') }),
}));
vi.mock('../api/useCommentsLive', () => ({ useCommentsLive: () => ({ isLive: false }) }));

const mutateCreate = vi.fn();
const useCommentsMock = vi.fn();

vi.mock('../api/commentHooks', () => ({
  useComments: (...args: unknown[]) => useCommentsMock(...args),
  useCreateComment: () => ({ mutate: mutateCreate, isPending: false }),
  useEditComment: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteComment: () => ({ mutate: vi.fn(), isPending: false }),
  useMentionable: () => ({ data: [] }),
}));

import { CommentsSection } from '../components/CommentsSection';

function comment(overrides: Partial<Comment> = {}): Comment {
  return {
    commentId: 'cmt_1',
    subject: { kind: 'asset', assetId: 'a1' },
    subjectKey: 'ASSET#a1',
    tenantId: 't1',
    author: { id: 'u-jane' },
    authorDisplayName: 'Jane Doe',
    body: 'hello world',
    parentCommentId: null,
    depth: 0,
    mentions: [],
    edited: false,
    deleted: false,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

beforeEach(() => {
  mutateCreate.mockReset();
  useCommentsMock.mockReset();
});
afterEach(() => cleanup());

describe('CommentsSection', () => {
  it('renders threads with author name', () => {
    useCommentsMock.mockReturnValue({ data: [comment()], isLoading: false, error: null });
    render(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.getByText('Jane Doe')).toBeInTheDocument();
    expect(screen.getByText('hello world')).toBeInTheDocument();
  });

  it('shows authorLabel instead of the author name when it is set', () => {
    useCommentsMock.mockReturnValue({
      data: [comment({ authorLabel: 'Pipeline: Proxy' })],
      isLoading: false,
      error: null,
    });
    render(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.getAllByText('Pipeline: Proxy').length).toBeGreaterThan(0);
    expect(screen.queryByText('Jane Doe')).not.toBeInTheDocument();
  });

  it('renders comment body as escaped text (no HTML injection)', () => {
    const evil = '<img src=x onerror=alert(1)>';
    useCommentsMock.mockReturnValue({
      data: [comment({ body: evil })],
      isLoading: false,
      error: null,
    });
    render(<CommentsSection subjectType="asset" subjectId="a1" />);
    // The raw string is present as text; no <img> element was created from it.
    expect(screen.getByText(evil)).toBeInTheDocument();
    expect(document.querySelector('img[onerror]')).toBeNull();
  });

  it('shows the empty state when there are no comments', () => {
    useCommentsMock.mockReturnValue({ data: [], isLoading: false, error: null });
    render(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.getByTestId('comments-empty')).toBeInTheDocument();
  });

  it('posts a root comment from the composer', () => {
    useCommentsMock.mockReturnValue({ data: [], isLoading: false, error: null });
    render(<CommentsSection subjectType="asset" subjectId="a1" />);
    const textarea = screen.getAllByRole('textbox')[0];
    fireEvent.change(textarea, { target: { value: 'new comment' } });
    fireEvent.click(screen.getByRole('button', { name: /SUBMIT/i }));
    expect(mutateCreate).toHaveBeenCalledWith({ body: 'new comment', mentions: [] });
  });

  it('shows the expand control only when onExpand is provided', () => {
    useCommentsMock.mockReturnValue({ data: [comment()], isLoading: false, error: null });
    const onExpand = vi.fn();
    const { rerender } = render(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.queryByTestId('comments-expand')).toBeNull();

    rerender(<CommentsSection subjectType="asset" subjectId="a1" onExpand={onExpand} />);
    fireEvent.click(screen.getByTestId('comments-expand'));
    expect(onExpand).toHaveBeenCalled();
  });

  it('shows a "new comments" pill when the list grows from live arrivals', () => {
    useCommentsMock.mockReturnValue({ data: [comment()], isLoading: false, error: null });
    const { rerender } = render(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.queryByTestId('new-comments-pill')).toBeNull();

    useCommentsMock.mockReturnValue({
      data: [comment(), comment({ commentId: 'cmt_2' })],
      isLoading: false,
      error: null,
    });
    rerender(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.getByTestId('new-comments-pill')).toBeInTheDocument();
  });
});

describe('CommentsSection — "N new" pill baseline (regression)', () => {
  it('does NOT show the pill on initial load, even with existing comments', () => {
    useCommentsMock.mockReturnValue({
      data: [comment(), comment({ commentId: 'cmt_2' })],
      isLoading: false,
      error: null,
    });
    render(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.queryByTestId('new-comments-pill')).toBeNull();
  });

  it('shows the pill only for comments arriving AFTER the first settled load', () => {
    useCommentsMock.mockReturnValue({ data: [comment()], isLoading: false, error: null });
    const { rerender } = render(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.queryByTestId('new-comments-pill')).toBeNull();

    // a live arrival after the baseline was established
    useCommentsMock.mockReturnValue({
      data: [comment(), comment({ commentId: 'cmt_live' })],
      isLoading: false,
      error: null,
    });
    rerender(<CommentsSection subjectType="asset" subjectId="a1" />);
    expect(screen.getByTestId('new-comments-pill')).toBeInTheDocument();
  });

  describe('asset segments', () => {
    const segment = {
      kind: 'asset_segment' as const,
      assetId: 'a1',
      extent: {
        kind: 'time_range' as const,
        timeRange: {
          start_time: { value: 80_040, rate: 1000 },
          duration: { value: 25_080, rate: 1000 },
        },
      },
    };
    const segmentKey = 'ASEG#a1#T#0000000080040000#0000000105120000';

    it('renders a segment comment with its extent as the anchor and seeks on click', () => {
      useCommentsMock.mockReturnValue({
        data: [comment({ subject: segment, subjectKey: segmentKey })],
        isLoading: false,
        error: null,
      });
      const onOpenExtent = vi.fn();
      render(<CommentsSection subjectType="asset" subjectId="a1" onOpenExtent={onOpenExtent} />);
      const chip = screen.getByTestId('comment-extent');
      expect(chip.textContent).toContain('00:01:20.040 → 00:01:45.120');
      fireEvent.click(chip);
      expect(onOpenExtent).toHaveBeenCalledWith(
        expect.objectContaining({ commentId: 'cmt_1', subjectKey: segmentKey })
      );
    });

    it('attaches a new root comment to the focused segment unless the toggle is off', () => {
      useCommentsMock.mockReturnValue({ data: [], isLoading: false, error: null });
      render(<CommentsSection subjectType="asset" subjectId="a1" focusedSegment={segment} />);
      const textarea = screen.getAllByRole('textbox')[0];
      fireEvent.change(textarea, { target: { value: 'on the moment' } });
      fireEvent.click(screen.getByRole('button', { name: /SUBMIT/i }));
      expect(mutateCreate).toHaveBeenLastCalledWith({
        body: 'on the moment',
        mentions: [],
        subject: segment,
      });

      fireEvent.click(screen.getByTestId('comment-on-segment').querySelector('input')!);
      fireEvent.change(textarea, { target: { value: 'on the whole' } });
      fireEvent.click(screen.getByRole('button', { name: /SUBMIT/i }));
      expect(mutateCreate).toHaveBeenLastCalledWith({ body: 'on the whole', mentions: [] });
    });

    it('offers no segment toggle without a focused segment', () => {
      useCommentsMock.mockReturnValue({ data: [], isLoading: false, error: null });
      render(<CommentsSection subjectType="asset" subjectId="a1" />);
      expect(screen.queryByTestId('comment-on-segment')).toBeNull();
    });
  });
});
