/**
 * CommentThreadView — reply targeting regressions.
 *
 * The composer previously rendered only when `replyingTo === root.commentId`, so
 * clicking Reply on an existing reply matched nothing and silently did nothing —
 * replying was impossible on any thread that already had a reply.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import type { Comment } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${Object.values(opts).join(',')}` : key,
  }),
}));
vi.mock('../api/commentHooks', () => ({ useMentionable: () => ({ data: [], isLoading: false }) }));

import { CommentThreadView } from '../components/CommentThreadView';

function c(id: string, parent: string | null, author = 'u1'): Comment {
  return {
    commentId: id,
    subject: { kind: 'asset', assetId: 'a1' },
    subjectKey: 'ASSET#a1',
    tenantId: 't1',
    author: { id: author },
    authorDisplayName: author === 'u1' ? 'Alice Chen' : 'Ben Okafor',
    body: `body-${id}`,
    parentCommentId: parent,
    depth: parent ? 1 : 0,
    mentions: [],
    edited: false,
    deleted: false,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
  };
}

const thread = { root: c('root', null), replies: [c('r1', 'root', 'u2')] };

function renderThread(replyingTo: string | null, onSubmitReply = vi.fn()) {
  render(
    <CommentThreadView
      thread={thread}
      resolveUser={(id) => (id === 'u1' ? 'Alice Chen' : 'Ben Okafor')}
      currentUserId="u1"
      canModerate={false}
      replyingTo={replyingTo}
      onStartReply={vi.fn()}
      onSubmitReply={onSubmitReply}
      isSubmittingReply={false}
      onEdit={vi.fn()}
      onDelete={vi.fn()}
    />
  );
  return onSubmitReply;
}

afterEach(() => cleanup());

describe('CommentThreadView reply targeting', () => {
  it('opens the composer when replying to the ROOT', () => {
    renderThread('root');
    expect(screen.getByTestId('reply-composer')).toBeInTheDocument();
  });

  it('opens the composer when replying to an EXISTING REPLY (regression)', () => {
    renderThread('r1');
    expect(screen.getByTestId('reply-composer')).toBeInTheDocument();
  });

  it('submits with the REPLY as parent when replying to a reply', () => {
    const onSubmitReply = renderThread('r1');
    const textarea = screen.getAllByRole('textbox')[0];
    fireEvent.change(textarea, { target: { value: 'nested reply' } });
    fireEvent.click(screen.getByRole('button', { name: /SUBMIT/i }));
    expect(onSubmitReply).toHaveBeenCalledWith('r1', 'nested reply', []);
  });

  it('shows no composer when nothing is being replied to', () => {
    renderThread(null);
    expect(screen.queryByTestId('reply-composer')).toBeNull();
  });
});

describe('nesting: indentation + explicit parent attribution', () => {
  // root -> r1 (depth 1, parent=root) -> r2 (depth 2, parent=r1)
  const nested = {
    root: c('root', null, 'u1'),
    replies: [
      { ...c('r1', 'root', 'u2'), depth: 1 },
      { ...c('r2', 'r1', 'u1'), depth: 2 },
    ],
  };

  function renderNested() {
    render(
      <CommentThreadView
        thread={nested}
        resolveUser={(id) => (id === 'u1' ? 'Alice Chen' : 'Ben Okafor')}
        currentUserId="u1"
        canModerate={false}
        replyingTo={null}
        onStartReply={vi.fn()}
        onSubmitReply={vi.fn()}
        isSubmittingReply={false}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />
    );
  }

  it('indents a depth-2 reply deeper than a depth-1 reply', () => {
    renderNested();
    const rows = screen.getAllByTestId('comment-row');
    const d1 = rows.find((r) => r.getAttribute('data-comment-id') === 'r1')!.parentElement!;
    const d2 = rows.find((r) => r.getAttribute('data-comment-id') === 'r2')!.parentElement!;
    expect(d1.getAttribute('data-depth')).toBe('1');
    expect(d2.getAttribute('data-depth')).toBe('2');
    const px = (el: HTMLElement) => parseInt(el.style.marginLeft || '0', 10);
    expect(px(d2)).toBeGreaterThan(px(d1));
  });

  it('attributes a reply-to-a-reply to its parent author', () => {
    renderNested();
    // r2 replies to r1 (Ben Okafor) — not to the root — so it must say so.
    expect(screen.getByTestId('reply-attribution')).toHaveTextContent('Ben Okafor');
  });

  it('does NOT attribute replies whose parent is the thread root', () => {
    render(
      <CommentThreadView
        thread={{ root: c('root', null, 'u1'), replies: [{ ...c('r1', 'root', 'u2'), depth: 1 }] }}
        resolveUser={(id) => (id === 'u1' ? 'Alice Chen' : 'Ben Okafor')}
        currentUserId="u1"
        canModerate={false}
        replyingTo={null}
        onStartReply={vi.fn()}
        onSubmitReply={vi.fn()}
        isSubmittingReply={false}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />
    );
    expect(screen.queryByTestId('reply-attribution')).toBeNull();
  });
});
