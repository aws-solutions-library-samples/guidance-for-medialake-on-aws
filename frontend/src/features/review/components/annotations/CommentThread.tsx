/**
 * CommentThread — threaded comments on an annotation.
 *
 * Renders comments to a depth of 3; replies deeper than that render at
 * depth 3. Supports an @mention input with suggestions drawn from the review
 * participants, author-only edit/delete, and freezes (read-only) when the
 * review is at a terminal status. Fully keyboard operable.
 */

import { useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { Pencil, Reply, Trash2 } from 'lucide-react';
import { Avatar, Button, Dialog, Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/components/ui/primitives';
import type { Comment } from '../../types/review';
import { useComments, useCreateComment, useDeleteComment, useUpdateComment } from '../../api';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import { formatRelativeTime } from '../../utils/review-formatters';
import { MentionInput } from './MentionInput';

const MAX_RENDER_DEPTH = 3;

interface CommentThreadProps {
  reviewId: string;
  annotationId: string;
  currentUserId: string;
  /** Candidate mention targets (review participants). */
  participants: string[];
  /** Frozen when the review is terminal (FR: threads freeze). */
  frozen?: boolean;
}

interface TreeNode extends Comment {
  children: TreeNode[];
}

/** Build a parent→children tree, clamping render depth to 3. */
function buildTree(comments: Comment[]): TreeNode[] {
  const byId = new Map<string, TreeNode>();
  comments.forEach((c) => byId.set(c.commentId, { ...c, children: [] }));
  const roots: TreeNode[] = [];
  byId.forEach((node) => {
    const parent = node.parentCommentId ? byId.get(node.parentCommentId) : undefined;
    if (parent) parent.children.push(node);
    else roots.push(node);
  });
  return roots;
}

export function CommentThread({
  reviewId,
  annotationId,
  currentUserId,
  participants,
  frozen = false,
}: CommentThreadProps) {
  const { t, i18n } = useI18n(['review', 'common']);
  const { data: comments = [], isLoading } = useComments(reviewId, annotationId);
  const createComment = useCreateComment(reviewId, annotationId);
  const updateComment = useUpdateComment(reviewId, annotationId);
  const deleteComment = useDeleteComment(reviewId, annotationId);
  const { resolveUser } = useUserLabels();

  const [replyTo, setReplyTo] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const tree = useMemo(() => buildTree(comments), [comments]);

  // Mention candidates carry friendly labels; the wire keeps ids.
  const mentionOptions = useMemo(
    () => participants.map((id) => ({ id, label: resolveUser(id) })),
    [participants, resolveUser]
  );

  const submit = (body: string, mentions: string[], parentCommentId?: string | null) => {
    createComment.mutate(
      { body, mentions, parentCommentId: parentCommentId ?? null },
      {
        onSuccess: () => setReplyTo(null),
        onError: () => toast.error(t('WORKSPACE.COMMENTS.POST_FAILED')),
      }
    );
  };

  const renderNode = (node: TreeNode, depth: number) => {
    const clampedDepth = Math.min(depth, MAX_RENDER_DEPTH);
    const isAuthor = node.author.id === currentUserId;
    const isEditing = editingId === node.commentId;
    return (
      <li key={node.commentId} style={{ marginLeft: clampedDepth * 16 }} className="space-y-1">
        <div className="flex items-start gap-2">
          <Avatar size="sm" />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <Tooltip content={node.author.id}>
                <span className="text-xs font-medium text-text">{resolveUser(node.author.id)}</span>
              </Tooltip>
              {node.createdAt && (
                <span className="text-xs text-text-secondary">
                  {formatRelativeTime(node.createdAt, i18n.language)}
                </span>
              )}
            </div>
            {isEditing ? (
              <MentionInput
                participants={mentionOptions}
                initialValue={node.body}
                submitLabel={t('common:ACTIONS.SAVE')}
                onSubmit={(body) => {
                  updateComment.mutate(
                    { commentId: node.commentId, body },
                    {
                      onSuccess: () => setEditingId(null),
                      onError: () => toast.error(t('WORKSPACE.COMMENTS.EDIT_FAILED')),
                    }
                  );
                }}
                onCancel={() => setEditingId(null)}
              />
            ) : (
              <p className="whitespace-pre-wrap break-words text-sm text-text">{node.body}</p>
            )}
            {!frozen && !isEditing && (
              <div className="mt-0.5 flex items-center gap-1">
                {depth < MAX_RENDER_DEPTH && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onPress={() => setReplyTo(replyTo === node.commentId ? null : node.commentId)}
                  >
                    <Reply size={12} />
                    {t('WORKSPACE.COMMENTS.REPLY')}
                  </Button>
                )}
                {isAuthor && (
                  <>
                    <Button variant="ghost" size="sm" onPress={() => setEditingId(node.commentId)}>
                      <Pencil size={12} />
                      {t('common:ACTIONS.EDIT')}
                    </Button>
                    <Button variant="ghost" size="sm" onPress={() => setDeletingId(node.commentId)}>
                      <Trash2 size={12} />
                      {t('common:ACTIONS.DELETE')}
                    </Button>
                  </>
                )}
              </div>
            )}
            {replyTo === node.commentId && !frozen && (
              <div className="mt-1">
                <MentionInput
                  participants={mentionOptions}
                  placeholder={t('WORKSPACE.COMMENTS.REPLY_PLACEHOLDER')}
                  submitLabel={t('WORKSPACE.COMMENTS.REPLY')}
                  onSubmit={(body, mentions) => submit(body, mentions, node.commentId)}
                  onCancel={() => setReplyTo(null)}
                />
              </div>
            )}
          </div>
        </div>
        {node.children.length > 0 && (
          <ul className={clsx('space-y-2')}>
            {node.children.map((c) => renderNode(c, depth + 1))}
          </ul>
        )}
      </li>
    );
  };

  return (
    <div className="space-y-2">
      {isLoading ? (
        <p className="text-xs text-text-secondary">{t('WORKSPACE.COMMENTS.LOADING')}</p>
      ) : (
        <ul className="space-y-2">{tree.map((node) => renderNode(node, 0))}</ul>
      )}
      {!frozen ? (
        <MentionInput
          participants={mentionOptions}
          placeholder={t('WORKSPACE.COMMENTS.PLACEHOLDER')}
          submitLabel={t('WORKSPACE.COMMENTS.POST')}
          onSubmit={(body, mentions) => submit(body, mentions, null)}
        />
      ) : (
        <p className="text-xs italic text-text-secondary">{t('WORKSPACE.COMMENTS.FROZEN')}</p>
      )}

      {/* Destructive-action confirmation (UX rule: no silent deletes). */}
      <Dialog
        isOpen={deletingId !== null}
        onClose={() => setDeletingId(null)}
        size="sm"
        aria-label={t('WORKSPACE.COMMENTS.DELETE_CONFIRM_TITLE')}
      >
        <h2 className="mb-2 text-base font-semibold text-text">
          {t('WORKSPACE.COMMENTS.DELETE_CONFIRM_TITLE')}
        </h2>
        <p className="text-sm text-text">{t('WORKSPACE.COMMENTS.DELETE_CONFIRM_BODY')}</p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setDeletingId(null)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="danger"
            onPress={() => {
              const id = deletingId;
              setDeletingId(null);
              if (id) {
                deleteComment.mutate(id, {
                  onError: () => toast.error(t('WORKSPACE.COMMENTS.DELETE_FAILED')),
                });
              }
            }}
          >
            {t('common:ACTIONS.DELETE')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}
