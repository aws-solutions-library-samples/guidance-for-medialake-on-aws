/**
 * AnnotationCard — one annotation with debounced body auto-save.
 *
 * Markdown body edits are committed on a ~800ms debounce via PUT (optimistic +
 * reconcile in the hook). If a write fails the mutation surfaces `isError`; the
 * card keeps the local edit and shows a retry affordance (no drafts
 * store). The OPEN↔RESOLVED toggle is an immediate PUT. Prior-cycle
 * annotations render read-only with a badge. Author-only edit/delete.
 */

import { extentPage, extentWindow } from '../../utils/subjects';
import { useState } from 'react';
import { clsx } from 'clsx';
import { CheckCircle2, Circle, MessageSquare, Trash2 } from 'lucide-react';
import { Badge, Button, Dialog, TextArea, Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { Annotation } from '../../types/review';
import { useDeleteAnnotation } from '../../api';
import { useNoteAutosave } from '../../hooks/useNoteAutosave';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import { formatRelativeTime, formatTimecode } from '../../utils/review-formatters';
import { CommentThread } from './CommentThread';
import { NoteSaveStatus } from './NoteSaveStatus';

interface AnnotationCardProps {
  reviewId: string;
  annotation: Annotation;
  revisionCycle: number;
  currentUserId: string;
  participants: string[];
  /** True when this annotation is from a prior revision cycle (read-only). */
  priorCycle?: boolean;
  /** True when the review is terminal (comments frozen). */
  frozen?: boolean;
  selected?: boolean;
  onSelect?: () => void;
}

export function AnnotationCard({
  reviewId,
  annotation,
  revisionCycle,
  currentUserId,
  participants,
  priorCycle = false,
  frozen = false,
  selected = false,
  onSelect,
}: AnnotationCardProps) {
  const { t, i18n } = useI18n(['review', 'common']);
  const remove = useDeleteAnnotation(reviewId, revisionCycle);
  const { resolveUser } = useUserLabels();

  const isAuthor = annotation.author.id === currentUserId;
  const editable = isAuthor && !priorCycle && !frozen;

  // Debounced auto-save with a visible Saving…/Saved/Retry state.
  const { body, setBody, state, retry, update } = useNoteAutosave(reviewId, annotation, {
    editable,
    revisionCycle,
  });
  const [showComments, setShowComments] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const toggleStatus = () => {
    const next = annotation.status === 'OPEN' ? 'RESOLVED' : 'OPEN';
    update.mutate({ annotationId: annotation.annotationId, data: { status: next } });
  };

  return (
    <div
      className={clsx(
        'rounded-md border p-3 transition-colors',
        selected ? 'border-primary bg-primary/5' : 'border-border'
      )}
    >
      <button
        type="button"
        onClick={onSelect}
        className="mb-1 flex w-full items-center justify-between gap-2 text-left"
      >
        <span className="flex items-center gap-2 text-xs text-text-secondary">
          <Tooltip content={annotation.author.id}>
            <span className="font-medium text-text">{resolveUser(annotation.author.id)}</span>
          </Tooltip>
          {annotation.commentType === 'TIMECODE' && extentWindow(annotation.extent) && (
            <span className="font-mono tabular-nums">
              {t('WORKSPACE.ANNOTATIONS.AT_TIME', {
                time: formatTimecode(extentWindow(annotation.extent)![0]),
              })}
            </span>
          )}
          {extentPage(annotation.extent) != null && (
            <span>
              {t('WORKSPACE.ANNOTATIONS.ON_PAGE', { page: extentPage(annotation.extent) })}
            </span>
          )}
          {annotation.createdAt && (
            <span>{formatRelativeTime(annotation.createdAt, i18n.language)}</span>
          )}
        </span>
        <span className="flex items-center gap-1">
          {priorCycle && <Badge variant="default">{t('WORKSPACE.ANNOTATIONS.PRIOR_CYCLE')}</Badge>}
          <Badge variant={annotation.status === 'RESOLVED' ? 'success' : 'warning'}>
            {t(
              annotation.status === 'RESOLVED'
                ? 'WORKSPACE.ANNOTATIONS.RESOLVED'
                : 'WORKSPACE.ANNOTATIONS.OPEN'
            )}
          </Badge>
        </span>
      </button>

      {editable ? (
        <TextArea
          value={body}
          rows={2}
          aria-label={t('WORKSPACE.ANNOTATIONS.BODY_LABEL')}
          onChange={setBody}
        />
      ) : (
        <p className="whitespace-pre-wrap break-words text-sm text-text">
          {annotation.body || t('WORKSPACE.ANNOTATIONS.NO_BODY')}
        </p>
      )}

      {editable && <NoteSaveStatus state={state} onRetry={retry} />}

      <div className="mt-1 flex items-center gap-1">
        <Button variant="ghost" size="sm" onPress={() => setShowComments((s) => !s)}>
          <MessageSquare size={12} />
          {t('WORKSPACE.ANNOTATIONS.COMMENTS')}
        </Button>
        {!priorCycle && !frozen && (
          <Button variant="ghost" size="sm" onPress={toggleStatus}>
            {annotation.status === 'RESOLVED' ? <Circle size={12} /> : <CheckCircle2 size={12} />}
            {t(
              annotation.status === 'RESOLVED'
                ? 'WORKSPACE.ANNOTATIONS.REOPEN'
                : 'WORKSPACE.ANNOTATIONS.RESOLVE'
            )}
          </Button>
        )}
        {editable && (
          <Button
            variant="ghost"
            size="sm"
            onPress={() => setConfirmDelete(true)}
            aria-label={t('common:ACTIONS.DELETE')}
          >
            <Trash2 size={12} />
          </Button>
        )}
      </div>

      {/* Destructive-action confirmation (UX rule: no silent deletes). */}
      <Dialog
        isOpen={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        size="sm"
        aria-label={t('WORKSPACE.ANNOTATIONS.DELETE_CONFIRM_TITLE')}
      >
        <h2 className="mb-2 text-base font-semibold text-text">
          {t('WORKSPACE.ANNOTATIONS.DELETE_CONFIRM_TITLE')}
        </h2>
        <p className="text-sm text-text">{t('WORKSPACE.ANNOTATIONS.DELETE_CONFIRM_BODY')}</p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setConfirmDelete(false)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="danger"
            onPress={() => {
              setConfirmDelete(false);
              remove.mutate(annotation.annotationId);
            }}
          >
            {t('common:ACTIONS.DELETE')}
          </Button>
        </div>
      </Dialog>

      {showComments && (
        <div className="mt-2 border-t border-border pt-2">
          <CommentThread
            reviewId={reviewId}
            annotationId={annotation.annotationId}
            currentUserId={currentUserId}
            participants={participants}
            frozen={frozen}
          />
        </div>
      )}
    </div>
  );
}
