/**
 * CommentThreadView — a root comment + its (collapsible) replies.
 *
 * Replies are indented under the root with a connecting rail. Long threads show
 * the latest few replies with a "show N earlier replies" expander so a busy
 * thread never dominates the panel; a targeted (deep-linked) or brand-new reply
 * forces the thread open.
 */

import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import type { Comment, CommentThread } from '../types';
import { CommentComposer } from './CommentComposer';
import { CommentRow } from './CommentRow';

/** How many replies to show before collapsing older ones. */
const VISIBLE_REPLIES = 3;

/**
 * Visual indent cap, matching the backend's `MAX_COMMENT_DEPTH`. Beyond this the
 * staircase would push text off-screen in the ~300px side panel, so depth stops
 * translating to indentation and the explicit "Reply to <name>" line carries the
 * relationship instead.
 */
const MAX_VISUAL_DEPTH = 3;

/** Pixels of extra indent per nesting level below the first reply level. */
const INDENT_STEP_PX = 14;

export interface CommentThreadViewProps {
  thread: CommentThread;
  resolveUser: (id: string | null | undefined) => string;
  currentUserId: string;
  canModerate: boolean;
  /** Comment id to force-expand + highlight (deep link / new reply). */
  focusCommentId?: string | null;
  replyingTo: string | null;
  onStartReply: (commentId: string | null) => void;
  onSubmitReply: (parentCommentId: string, body: string, mentions: unknown[]) => void;
  isSubmittingReply: boolean;
  onEdit: (comment: Comment, body: string) => void;
  /** Seek/open the asset at a segment comment's extent. */
  onOpenExtent?: (comment: Comment) => void;
  onDelete: (comment: Comment) => void;
}

export function CommentThreadView({
  thread,
  resolveUser,
  currentUserId,
  canModerate,
  focusCommentId,
  replyingTo,
  onStartReply,
  onSubmitReply,
  isSubmittingReply,
  onEdit,
  onOpenExtent,
  onDelete,
}: CommentThreadViewProps) {
  const { t } = useI18n(['assets']);
  const { root, replies } = thread;

  // Every comment in this thread, for resolving a reply's parent (to attribute it).
  const byId = useMemo(() => {
    const m = new Map<string, Comment>();
    m.set(root.commentId, root);
    for (const r of replies) m.set(r.commentId, r);
    return m;
  }, [root, replies]);

  const focusInThread =
    focusCommentId != null &&
    (focusCommentId === root.commentId || replies.some((r) => r.commentId === focusCommentId));

  const [expanded, setExpanded] = useState(focusInThread);
  const showAll = expanded || replies.length <= VISIBLE_REPLIES;
  const shown = showAll ? replies : replies.slice(replies.length - VISIBLE_REPLIES);
  const hiddenCount = replies.length - shown.length;

  /**
   * The composer opens for a Reply on the root OR on any reply in this thread.
   *
   * It previously rendered only when `replyingTo === root.commentId`, so clicking
   * Reply on an existing reply set `replyingTo` to that reply's id, matched
   * nothing, and silently did nothing — replying was impossible on any thread
   * that already had a reply.
   */
  const replyTarget =
    replyingTo === root.commentId
      ? root
      : (replies.find((r) => r.commentId === replyingTo) ?? null);

  return (
    <section
      className="rounded-lg border border-border/60 bg-surface/40 p-2.5"
      data-testid="comment-thread"
      data-comment-id={root.commentId}
    >
      <CommentRow
        comment={root}
        resolveUser={resolveUser}
        currentUserId={currentUserId}
        canModerate={canModerate}
        onReply={(c) => onStartReply(c.commentId)}
        onEdit={onEdit}
        onOpenExtent={onOpenExtent}
        onDelete={onDelete}
      />

      {replies.length > 0 && (
        <div className="ml-4 mt-1 border-l border-border/60 pl-3">
          {hiddenCount > 0 && (
            <button
              type="button"
              className="mb-1 text-[10px] font-medium text-primary hover:underline"
              onClick={() => setExpanded(true)}
              data-testid="show-earlier-replies"
            >
              {t('DETAIL.COMMENTS.SHOW_EARLIER', { count: hiddenCount })}
            </button>
          )}
          {shown.map((reply) => {
            // Indent by nesting depth (capped), and state the reply target
            // explicitly whenever it is not the thread root — reply-collapsing can
            // hide the parent, so indentation alone cannot convey it.
            const level = Math.min(Math.max(reply.depth, 1), MAX_VISUAL_DEPTH);
            const parent = reply.parentCommentId ? byId.get(reply.parentCommentId) : undefined;
            const parentIsRoot = !parent || parent.commentId === root.commentId;
            const replyToName = parentIsRoot
              ? null
              : parent.authorLabel?.trim() ||
                parent.authorDisplayName?.trim() ||
                resolveUser(parent.author.id);
            return (
              <div
                key={reply.commentId}
                style={{ marginLeft: (level - 1) * INDENT_STEP_PX }}
                className={level > 1 ? 'border-l border-border/40 pl-2' : undefined}
                data-depth={level}
              >
                <CommentRow
                  comment={reply}
                  resolveUser={resolveUser}
                  currentUserId={currentUserId}
                  canModerate={canModerate}
                  isReply
                  replyToName={replyToName}
                  onReply={(c) => onStartReply(c.commentId)}
                  onEdit={onEdit}
                  onOpenExtent={onOpenExtent}
                  onDelete={onDelete}
                />
              </div>
            );
          })}
        </div>
      )}

      {replyTarget && (
        <div className="ml-4 mt-2 pl-3" data-testid="reply-composer">
          <div className="mb-1 flex items-center gap-1.5 text-[10px] text-text-tertiary">
            <span>
              {t('DETAIL.COMMENTS.REPLYING_TO', {
                name: resolveUser(replyTarget.author.id),
              })}
            </span>
            <button
              type="button"
              className="hover:text-text hover:underline"
              onClick={() => onStartReply(null)}
            >
              {t('DETAIL.COMMENTS.CANCEL')}
            </button>
          </div>
          <CommentComposer
            compact
            autoFocus
            isSubmitting={isSubmittingReply}
            placeholder={t('DETAIL.COMMENTS.REPLY_PLACEHOLDER')}
            onSubmit={(body, mentions) => onSubmitReply(replyTarget.commentId, body, mentions)}
          />
        </div>
      )}
    </section>
  );
}
