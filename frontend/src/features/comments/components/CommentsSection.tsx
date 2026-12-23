/**
 * CommentsSection — the live comments UI for a subject.
 *
 * Subject-agnostic: takes `{subjectType, subjectId}` so the same component
 * mounts on asset detail now and entity detail later. Renders a composer, the
 * thread list (root load-more + per-thread reply collapse), a header with the
 * total count and a newest/oldest sort toggle, and applies live create/edit/
 * delete frames over the shared WebSocket. Realtime is an enhancement — the
 * fetched list is the source of truth.
 */

import { useMemo, useRef, useState } from 'react';
import { ArrowDown, Maximize2, MessageSquare } from 'lucide-react';
import { useI18n } from '@/i18n';
import { confirm } from '@/shared/components/feedback';
import { useAuthUser } from '@/features/auth';
import { usePermission } from '@/authorization/hooks';
import { Checkbox, Spinner } from '@/shared/components/ui/primitives';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import {
  useComments,
  useCreateComment,
  useDeleteComment,
  useEditComment,
  useMentionable,
} from '../api/commentHooks';
import { useCommentsLive } from '../api/useCommentsLive';
import type { Comment, MentionTarget, SubjectType } from '../types';
import type { Ref } from '@/shared/types/ref';
import { describeExtent } from '@/features/asset-bin/utils/toBinItem';
import { Scissors } from 'lucide-react';
import { filterThreadsByParticipants, groupThreads, participantsOf } from '../utils';
import { CommentComposer } from './CommentComposer';
import { CommentThreadView } from './CommentThreadView';
import { ParticipantFilter } from './ParticipantFilter';

/** How many root threads to show per page. */
const ROOTS_PER_PAGE = 10;

export interface CommentsSectionProps {
  /** The OWNER the thread mounts on: `asset` + its id. */
  subjectType: SubjectType;
  subjectId: string;
  /** Comment id to focus/expand (from a deep link `?comment=`). */
  focusCommentId?: string | null;
  /** Show the "expand to wider view" control (hidden when already expanded). */
  onExpand?: () => void;
  /**
   * The asset segment the surface is focused on (the selected row, the deep-linked
   * `?seg=`). When present the composer can attach the new comment to it instead of
   * the whole asset.
   */
  focusedSegment?: Ref | null;
  /** Seek/open the asset at a segment comment's extent. */
  onOpenExtent?: (comment: Comment) => void;
}

export function CommentsSection({
  subjectType,
  subjectId,
  focusCommentId,
  onExpand,
  focusedSegment = null,
  onOpenExtent,
}: CommentsSectionProps) {
  const { t } = useI18n(['assets']);
  const user = useAuthUser();
  const { hasScope } = usePermission();
  const { resolveUser } = useUserLabels();

  const { data: comments = [], isLoading, error } = useComments(subjectType, subjectId);
  useCommentsLive(subjectType, subjectId);
  // Warm the mention directory as soon as the panel opens, so the @ popover has
  // data before the user can type. The composer reads the same cached query.
  useMentionable('', true);

  const createComment = useCreateComment(subjectType, subjectId);
  const editComment = useEditComment(subjectType, subjectId);
  const deleteComment = useDeleteComment(subjectType, subjectId);

  const [sortNewest, setSortNewest] = useState(true);
  const [visibleRoots, setVisibleRoots] = useState(ROOTS_PER_PAGE);
  const [replyingTo, setReplyingTo] = useState<string | null>(null);
  // Whether a NEW root comment attaches to the focused segment. Replies
  // always attach to their parent's subject.
  const [onSegment, setOnSegment] = useState(true);
  const composerSubject: Ref | undefined =
    focusedSegment && focusedSegment.kind === 'asset_segment' && onSegment
      ? focusedSegment
      : undefined;

  // "N new comments" pill.
  //
  // Only comments beyond the baseline captured at the FIRST SETTLED LOAD count as
  // new. Seeding that baseline on the first render (while the list was still
  // empty) previously made the initial load look like N new arrivals, so a freshly
  // opened panel always showed a false badge.
  //
  // Uses the React-sanctioned "adjust state during render" pattern rather than an
  // effect: setting state during render converges immediately without the
  // cascading re-render an effect would cause, and avoids reading refs in render.
  const listTopRef = useRef<HTMLDivElement>(null);
  const subjectKey = `${subjectType}:${subjectId}`;
  const [seenSubject, setSeenSubject] = useState(subjectKey);
  const [baseline, setBaseline] = useState<number | null>(null);
  const [dismissedCount, setDismissedCount] = useState(0);

  if (seenSubject !== subjectKey) {
    // Subject changed — forget everything so counts never leak across assets.
    setSeenSubject(subjectKey);
    setBaseline(null);
    setDismissedCount(0);
  } else if (baseline === null && !isLoading) {
    setBaseline(comments.length); // first settled load — nothing is "new"
  }

  const newCount =
    baseline === null ? 0 : Math.max(0, comments.length - Math.max(baseline, dismissedCount));

  const scrollToTop = () => {
    listTopRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    setDismissedCount(comments.length);
  };

  const canModerate = hasScope?.('assets.comments:moderate') ?? false;
  const currentUserId = user?.id ?? '';

  // Participant filter: ids explicitly turned OFF (empty = everyone shown), so
  // the default stays correct as comments load and new participants appear.
  const [deselected, setDeselected] = useState<Set<string>>(new Set());
  const nameFor = (c: Comment) =>
    c.authorLabel?.trim() || c.authorDisplayName?.trim() || resolveUser(c.author.id);
  const participants = useMemo(
    () => participantsOf(comments, nameFor),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- nameFor is stable per render set
    [comments, resolveUser]
  );

  const toggleParticipant = (id: string) =>
    setDeselected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const threads = useMemo(() => {
    const grouped = filterThreadsByParticipants(groupThreads(comments), deselected);
    return sortNewest ? grouped : [...grouped].reverse();
  }, [comments, sortNewest, deselected]);

  const shownThreads = threads.slice(0, visibleRoots);
  // Everyone filtered out — distinguish "no comments yet" from "your filter hid them".
  const filteredToNothing = comments.length > 0 && threads.length === 0;

  const submitRoot = (body: string, mentions: MentionTarget[]) =>
    createComment.mutate({
      body,
      mentions,
      ...(composerSubject ? { subject: composerSubject } : {}),
    });

  const submitReply = (parentCommentId: string, body: string, mentions: unknown[]) => {
    // A reply lives in its parent's thread, whichever subject that is.
    const parent = comments.find((c) => c.commentId === parentCommentId);
    const subject = parent?.subject.kind === 'asset_segment' ? parent.subject : undefined;
    createComment.mutate(
      {
        body,
        parentCommentId,
        mentions: mentions as MentionTarget[],
        ...(subject ? { subject } : {}),
      },
      { onSuccess: () => setReplyingTo(null) }
    );
  };

  const onEdit = (comment: Comment, body: string) => editComment.mutate({ comment, body });

  // Deleting a comment is permanent (replies stay, attributed to a removed
  // parent) — it must never fire off a single stray click on a small row
  // action. Uses the shared themed confirm(), never window.confirm.
  const onDelete = async (comment: Comment) => {
    const ok = await confirm({
      title: t('DETAIL.COMMENTS.DELETE_CONFIRM_TITLE'),
      message: t('DETAIL.COMMENTS.DELETE_CONFIRM_MESSAGE'),
      confirmLabel: t('DETAIL.COMMENTS.DELETE_CONFIRM_ACTION'),
      tone: 'danger',
    });
    if (!ok) return;
    deleteComment.mutate(comment);
  };

  return (
    <div className="flex flex-col gap-2.5" data-testid="comments-section">
      <div className="flex items-center justify-between">
        <span className="flex items-center gap-2 text-xs font-bold text-text">
          <MessageSquare size={13} aria-hidden="true" className="text-text-tertiary" />
          {t('DETAIL.COMMENTS.TITLE', { count: comments.length })}
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="text-[10px] text-text-tertiary hover:text-text"
            onClick={() => setSortNewest((s) => !s)}
          >
            {sortNewest ? t('DETAIL.COMMENTS.SORT_NEWEST') : t('DETAIL.COMMENTS.SORT_OLDEST')}
          </button>
          {onExpand && (
            <button
              type="button"
              className="flex items-center gap-1 text-[10px] text-text-tertiary hover:text-text"
              onClick={onExpand}
              aria-label={t('DETAIL.COMMENTS.EXPAND')}
              data-testid="comments-expand"
            >
              <Maximize2 size={12} aria-hidden="true" />
              {t('DETAIL.COMMENTS.EXPAND')}
            </button>
          )}
        </div>
      </div>

      {newCount > 0 && (
        <button
          type="button"
          className="mx-auto flex items-center gap-1 rounded-full border border-border bg-surface px-2.5 py-0.5 text-[10px] font-medium text-primary shadow-sm hover:bg-surface-variant"
          onClick={scrollToTop}
          data-testid="new-comments-pill"
        >
          {t('DETAIL.COMMENTS.NEW_COUNT', { count: newCount })}
          <ArrowDown size={11} aria-hidden="true" />
        </button>
      )}

      <div ref={listTopRef} />

      <ParticipantFilter
        participants={participants}
        deselected={deselected}
        onToggle={toggleParticipant}
        onReset={() => setDeselected(new Set())}
      />

      {focusedSegment && focusedSegment.kind === 'asset_segment' && (
        <div
          className="rounded-md border border-border bg-surface px-2 py-1.5 text-xs text-text-secondary"
          data-testid="comment-on-segment"
        >
          <Checkbox isSelected={onSegment} onChange={setOnSegment}>
            <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
              <span>{t('DETAIL.COMMENTS.ATTACH_TO_THIS_SEGMENT')}</span>
              <span className="inline-flex items-center gap-1 whitespace-nowrap rounded bg-surface-variant px-1.5 py-0.5 tabular-nums text-text">
                <Scissors size={11} aria-hidden="true" />
                {describeExtent(focusedSegment.extent)}
              </span>
            </span>
          </Checkbox>
        </div>
      )}

      <CommentComposer isSubmitting={createComment.isPending} onSubmit={submitRoot} />

      {isLoading && (
        <div className="flex justify-center py-6">
          <Spinner size="md" label={t('DETAIL.COMMENTS.LOADING')} />
        </div>
      )}

      {error && (
        <p className="text-xs text-text-tertiary" data-testid="comments-error">
          {t('DETAIL.COMMENTS.LOAD_FAILED')}
        </p>
      )}

      {!isLoading && !error && threads.length === 0 && !filteredToNothing && (
        <p className="text-[11px] text-text-tertiary" data-testid="comments-empty">
          {t('DETAIL.COMMENTS.EMPTY')}
        </p>
      )}

      {!isLoading && !error && filteredToNothing && (
        <div className="flex flex-col items-start gap-1" data-testid="comments-filtered-empty">
          <p className="text-[11px] text-text-tertiary">
            {t('DETAIL.COMMENTS.NO_MATCHING_PARTICIPANTS')}
          </p>
          <button
            type="button"
            className="text-[10px] text-primary hover:underline"
            onClick={() => setDeselected(new Set())}
          >
            {t('DETAIL.COMMENTS.SHOW_ALL')}
          </button>
        </div>
      )}

      <div className="flex flex-col gap-2">
        {shownThreads.map((thread) => (
          <CommentThreadView
            key={thread.root.commentId}
            thread={thread}
            resolveUser={resolveUser}
            currentUserId={currentUserId}
            canModerate={canModerate}
            focusCommentId={focusCommentId}
            replyingTo={replyingTo}
            onStartReply={setReplyingTo}
            onSubmitReply={submitReply}
            isSubmittingReply={createComment.isPending}
            onEdit={onEdit}
            onDelete={onDelete}
            onOpenExtent={onOpenExtent}
          />
        ))}
      </div>

      {threads.length > visibleRoots && (
        <button
          type="button"
          className="self-center text-[11px] font-medium text-primary hover:underline"
          onClick={() => setVisibleRoots((n) => n + ROOTS_PER_PAGE)}
          data-testid="load-more-threads"
        >
          {t('DETAIL.COMMENTS.LOAD_MORE', { count: threads.length - visibleRoots })}
        </button>
      )}
    </div>
  );
}
