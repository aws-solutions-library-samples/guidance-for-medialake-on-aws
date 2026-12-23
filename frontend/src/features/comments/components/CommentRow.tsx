/**
 * CommentRow — one comment (root or reply): avatar, author, timestamp, body,
 * actions.
 *
 * Identity is resolved via the shared `useUserLabels` resolver (full name →
 * email → id tooltip) and rendered with the shared `Avatar` primitive
 * (image → initials fallback; picture avatars are a later capability). Body is
 * rendered as ESCAPED text (never HTML) and mention chips derive from the
 * resolved `mentions` list, not from parsing body text.
 */

import { memo, useState } from 'react';
import { clsx } from 'clsx';
import { describeExtent } from '@/features/asset-bin/utils/toBinItem';
import { CornerDownRight, Scissors, Pencil, Reply, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Avatar, Button } from '@/shared/components/ui/primitives';
import { getInitials } from '@/shared/utils/initials';
import { formatRelativeTime, formatTimestampFull } from '@/shared/utils/format';
import type { Comment } from '../types';
import { avatarColor } from '../utils';

export interface CommentRowProps {
  comment: Comment;
  /** Resolve a user id to a friendly display name (from useUserLabels). */
  resolveUser: (id: string | null | undefined) => string;
  /** The current user id, to decide edit/delete affordances. */
  currentUserId: string;
  /** Whether the current user may moderate (delete others'). */
  canModerate: boolean;
  isReply?: boolean;
  /**
   * Display name of the comment this one replies to, when that target is NOT the
   * thread root. Rendered as an explicit "Reply to <name>" line.
   *
   * Indentation alone cannot carry this: it is capped at MAX_COMMENT_DEPTH for the
   * narrow panel, and reply-collapsing can hide the parent entirely, so the
   * relationship has to be stated rather than implied.
   */
  replyToName?: string | null;
  /**
   * Seek/open the asset at a segment comment's extent (the extent is
   * the anchor). Absent on surfaces that cannot seek; the chip still names the extent.
   */
  onOpenExtent?: (comment: Comment) => void;
  onReply?: (comment: Comment) => void;
  onEdit?: (comment: Comment, body: string) => void;
  onDelete?: (comment: Comment) => void;
}

export const CommentRow = memo(function CommentRow({
  comment,
  resolveUser,
  currentUserId,
  canModerate,
  isReply = false,
  replyToName = null,
  onOpenExtent,
  onReply,
  onEdit,
  onDelete,
}: CommentRowProps) {
  const { t } = useI18n(['assets', 'common']);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(comment.body);

  /**
   * Author label: prefer the server-resolved `authorDisplayName`, then the
   * client-side resolver, and only fall back to the raw id as a last resort.
   *
   * The client resolver depends on the admin-only `users:list` scope, so for
   * ordinary roles it returned the raw Cognito sub and the avatar showed the
   * first two characters of a UUID. The server now
   * resolves the name, so every role sees a person.
   */
  const resolved =
    comment.authorLabel?.trim() ||
    comment.authorDisplayName?.trim() ||
    resolveUser(comment.author.id);
  const looksLikeRawId = resolved === comment.author.id;
  const authorName = looksLikeRawId ? t('DETAIL.COMMENTS.UNKNOWN_AUTHOR') : resolved;
  // Never derive initials from a UUID — use a neutral glyph instead.
  const initials = looksLikeRawId ? '?' : getInitials(authorName, '');
  const isAuthor = comment.author.id === currentUserId;
  const canDelete = !comment.deleted && (isAuthor || canModerate);
  const canEdit = !comment.deleted && isAuthor;

  return (
    <div
      className={clsx('flex gap-2.5', isReply && 'mt-2')}
      data-testid="comment-row"
      data-comment-id={comment.commentId}
    >
      <Avatar
        size={isReply ? 'sm' : 'md'}
        initials={initials}
        alt={authorName}
        style={{ backgroundColor: avatarColor(comment.author.id) }}
        className="text-white"
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2">
          <span className="text-xs font-semibold text-text">{authorName}</span>
          <span
            className="text-[10px] text-text-tertiary"
            title={formatTimestampFull(comment.createdAt)}
          >
            {formatRelativeTime(comment.createdAt)}
          </span>
          {comment.edited && !comment.deleted && (
            <span
              className="text-[10px] text-text-tertiary"
              title={formatTimestampFull(comment.updatedAt)}
            >
              {t('DETAIL.COMMENTS.EDITED')}
            </span>
          )}
        </div>

        {comment.subject.kind === 'asset_segment' && (
          <button
            type="button"
            className={clsx(
              'mt-0.5 inline-flex items-center gap-1 rounded-full border border-border bg-surface px-1.5 py-0.5',
              'text-[10px] tabular-nums text-text-secondary',
              onOpenExtent && 'hover:border-primary hover:text-primary'
            )}
            onClick={onOpenExtent ? () => onOpenExtent(comment) : undefined}
            disabled={!onOpenExtent}
            aria-label={t('DETAIL.COMMENTS.ON_SEGMENT', {
              extent: describeExtent(comment.subject.extent),
            })}
            data-testid="comment-extent"
          >
            <Scissors size={10} aria-hidden="true" />
            {describeExtent(comment.subject.extent)}
          </button>
        )}

        {replyToName && (
          <div
            className="mt-0.5 flex items-center gap-1 text-[10px] text-text-tertiary"
            data-testid="reply-attribution"
          >
            <CornerDownRight size={10} aria-hidden="true" />
            <span>{t('DETAIL.COMMENTS.REPLY_TO', { name: replyToName })}</span>
          </div>
        )}

        {editing ? (
          <div className="mt-1 flex flex-col gap-1.5">
            <textarea
              className="w-full rounded-md border border-border bg-surface px-2 py-1 text-xs text-text"
              rows={2}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              aria-label={t('DETAIL.COMMENTS.EDIT_LABEL')}
            />
            <div className="flex gap-1.5">
              <Button
                size="sm"
                variant="primary"
                className="h-6 px-2 text-[10px]"
                isDisabled={!draft.trim()}
                onPress={() => {
                  onEdit?.(comment, draft.trim());
                  setEditing(false);
                }}
              >
                {t('DETAIL.COMMENTS.SAVE')}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                className="h-6 px-2 text-[10px]"
                onPress={() => {
                  setDraft(comment.body);
                  setEditing(false);
                }}
              >
                {t('DETAIL.COMMENTS.CANCEL')}
              </Button>
            </div>
          </div>
        ) : (
          <p
            className={clsx(
              'mt-0.5 whitespace-pre-wrap break-words text-xs',
              comment.deleted ? 'italic text-text-tertiary' : 'text-text-secondary'
            )}
          >
            {comment.body}
          </p>
        )}

        {!editing && (
          <div className="mt-1 flex items-center gap-2">
            {onReply && !comment.deleted && (
              <button
                type="button"
                className="flex items-center gap-1 text-[10px] text-text-tertiary hover:text-text"
                onClick={() => onReply(comment)}
              >
                <Reply size={11} aria-hidden="true" />
                {t('DETAIL.COMMENTS.REPLY')}
              </button>
            )}
            {canEdit && (
              <button
                type="button"
                className="flex items-center gap-1 text-[10px] text-text-tertiary hover:text-text"
                onClick={() => setEditing(true)}
              >
                <Pencil size={11} aria-hidden="true" />
                {t('DETAIL.COMMENTS.EDIT')}
              </button>
            )}
            {canDelete && (
              <button
                type="button"
                className="flex items-center gap-1 text-[10px] text-text-tertiary hover:text-danger"
                onClick={() => onDelete?.(comment)}
              >
                <Trash2 size={11} aria-hidden="true" />
                {t('DETAIL.COMMENTS.DELETE')}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
});
