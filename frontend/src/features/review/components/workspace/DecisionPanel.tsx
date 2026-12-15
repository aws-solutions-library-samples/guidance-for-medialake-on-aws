/**
 * DecisionPanel — per-segment + whole-review decision flow.
 *
 * Segmented reviews get a per-segment approve/reject panel with a
 * running aggregate preview: all-approved→approved, all-rejected→
 * rejected, mixed→partially_approved. Segmentless reviews get the whole-review
 * flow (approve / reject / request_changes). `request_changes` requires notes;
 * `approve`/`request_changes` are gated client-side on checklist completeness.
 * Every decision call sends a fresh Idempotency-Key; a 409
 * (`CONFLICT` / REVIEW_ALREADY_DECIDED) refreshes + toasts. Skip (required
 * reason), reassign (one step over the assignee list) and move to another queue live
 * here too. Keyboard operable.
 */

import { subjectStatesOf } from '../../utils/subjects';
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowRightLeft, Check, RefreshCw, SkipForward, UserPlus, X } from 'lucide-react';
import {
  Badge,
  Button,
  Dialog,
  Select,
  SelectItem,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useAuthUser } from '@/features/auth';
import type { Capability, Review, ReviewDecision, ReviewType } from '../../types/review';
import {
  newIdempotencyKey,
  reviewKeys,
  useMoveReview,
  useReassignReview,
  useReviewQueues,
  useSkipReview,
  useSubmitDecision,
} from '../../api';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import {
  aggregateSegmentStatus,
  isChecklistSatisfied,
  isSegmented,
  type ChecklistItemState,
} from '../../utils/decision-logic';
import { Gated } from './Gated';
import { useCapabilityReason } from '../../hooks/useCapabilityReason';

interface DecisionPanelProps {
  review: Review;
  reviewType: ReviewType | null;
  checklist: ChecklistItemState[];
  /** The active segment (per-segment flow targets this). */
  activeSegmentId: string | null;
  /** Friendly label of the active segment for the "Deciding:" context line. */
  activeSegmentLabel?: string | null;
  /** Fired after a finalizing decision so the shell can offer Next Review. */
  onDecided?: () => void;
}

export function DecisionPanel({
  review,
  reviewType,
  checklist,
  activeSegmentId,
  activeSegmentLabel,
  onDecided,
}: DecisionPanelProps) {
  const { t } = useI18n(['review', 'common']);
  const segmented = isSegmented(review);
  const submitDecision = useSubmitDecision(review.reviewId);
  const skipReview = useSkipReview(review.reviewId);
  const reassignReview = useReassignReview(review.reviewId);
  const { userOptions, usersFailed } = useUserLabels();
  const moveReview = useMoveReview();
  const { data: queues } = useReviewQueues();
  const authUser = useAuthUser();
  const queryClient = useQueryClient();

  // Handing a review on replaces the caller's own place among the assignees; anyone else
  // (the requester, an admin) adds the person. The server applies the whole list in one
  // version-guarded step (F-H1).
  const handedOn = (target: string) => {
    const me = authUser?.id;
    const kept = review.assignees.filter((a) => a !== me && a !== target);
    return [...kept, target];
  };

  // What THIS caller may do, from the server (same predicates the routes enforce). Absent
  // on an older payload: treat as allowed and let the server answer.
  const allow = (c: Capability | undefined) => c?.allowed ?? true;
  const decideCap = review.viewer?.decide;
  const canDecide = allow(decideCap);
  const canSkip = allow(review.viewer?.skip);
  const canReassign = allow(review.viewer?.reassign);
  const reasonText = useCapabilityReason();
  const decideReason = reasonText(decideCap);

  const reassign = (assignees: string[], successKey: string) =>
    reassignReview.mutate(
      { assignees, expectedVersion: review.version },
      {
        onSuccess: () => {
          setReassignOpen(false);
          setReassignTarget('');
          toast.success(t(successKey));
          onDecided?.();
        },
        onError: (err) =>
          toast.error(
            t(
              (err as { status?: number }).status === 409
                ? 'WORKSPACE.DECISION.REASSIGN_STALE'
                : 'WORKSPACE.DECISION.REASSIGN_FAILED'
            )
          ),
      }
    );

  const [notes, setNotes] = useState('');
  const [confirm, setConfirm] = useState<ReviewDecision | null>(null);
  const [skipOpen, setSkipOpen] = useState(false);
  const [skipReason, setSkipReason] = useState('');
  const [reassignOpen, setReassignOpen] = useState(false);
  const [reassignTarget, setReassignTarget] = useState('');
  const [moveOpen, setMoveOpen] = useState(false);
  const [moveTarget, setMoveTarget] = useState('');
  const moveOptions = (queues ?? [])
    .filter((q) => q.queueId !== review.queueId)
    .map((q) => ({ id: q.queueId, label: q.name }));

  const allowed = reviewType?.allowedDecisions ?? ['approve', 'reject', 'request_changes'];
  const canRequestChanges = allowed.includes('request_changes');
  const notesHintId = `decision-notes-hint-${review.reviewId}`;
  const checklistOk = isChecklistSatisfied(reviewType, checklist);

  const aggregatePreview = aggregateSegmentStatus(subjectStatesOf(review));

  const checklistPayload = checklist.length > 0 ? checklist : null;

  /**
   * Handle a decision-submission error, distinguishing the 409 race.
   *
   * On 409 the review is refetched in place rather than advancing to the next one: the
   * reviewer needs to see the outcome someone else already recorded on THIS review. The
   * refreshed review is terminal, so the workspace freezes and shows its status.
   */
  const handleError = (err: unknown) => {
    const { status, code } = (err as { status?: number; code?: string }) ?? {};
    if (status === 409) {
      toast.error(t('WORKSPACE.DECISION.ALREADY_DECIDED'));
      void queryClient.invalidateQueries({ queryKey: reviewKeys.detail(review.reviewId) });
      return;
    }
    logger.warn('[DecisionPanel] decision failed', { error: err });
    if (code === 'SELF_REVIEW_FORBIDDEN') {
      toast.error(t('WORKSPACE.DECISION.SELF_REVIEW_FORBIDDEN'));
    } else if (code === 'NOT_ASSIGNED' || status === 403) {
      toast.error(t('WORKSPACE.DECISION.NOT_ASSIGNED'));
    } else {
      // Network and 5xx failures: the notes are kept, so retrying is safe.
      toast.error(t('WORKSPACE.DECISION.SUBMIT_FAILED'));
    }
  };

  /** Submit a per-segment approve/reject for the active segment. */
  const submitSegment = (verb: 'approve' | 'reject') => {
    if (!activeSegmentId) {
      toast.error(t('WORKSPACE.DECISION.NO_SEGMENT'));
      return;
    }
    submitDecision.mutate(
      {
        input: {
          decision: verb,
          subjectKey: activeSegmentId,
          checklist: checklistPayload,
        },
        idempotencyKey: newIdempotencyKey(),
      },
      {
        onSuccess: (result) => {
          if (result.finalized) {
            toast.success(t('WORKSPACE.DECISION.FINALIZED'));
            onDecided?.();
          }
        },
        onError: handleError,
      }
    );
  };

  /** Submit a whole-review decision (segmentless, or request_changes). */
  const submitWhole = (verb: ReviewDecision) => {
    if (verb === 'request_changes' && !notes.trim()) {
      toast.error(t('WORKSPACE.DECISION.NOTES_REQUIRED'));
      return;
    }
    submitDecision.mutate(
      {
        input: { decision: verb, notes: notes.trim(), checklist: checklistPayload },
        idempotencyKey: newIdempotencyKey(),
      },
      {
        onSuccess: () => {
          toast.success(t('WORKSPACE.DECISION.FINALIZED'));
          setConfirm(null);
          onDecided?.();
        },
        onError: (err) => {
          setConfirm(null);
          handleError(err);
        },
      }
    );
  };

  const busy = submitDecision.isPending;

  return (
    <div className="space-y-3 p-3">
      {/* --- Per-segment flow --- */}
      {segmented && (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-text">
              {t('WORKSPACE.DECISION.SEGMENT_TITLE')}
            </h3>
            {aggregatePreview && (
              <Badge
                variant={
                  aggregatePreview === 'approved'
                    ? 'success'
                    : aggregatePreview === 'rejected'
                      ? 'danger'
                      : 'warning'
                }
              >
                {t('WORKSPACE.DECISION.AGGREGATE_PREVIEW', {
                  status: t(`STATUS.${aggregatePreview.toUpperCase()}`),
                })}
              </Badge>
            )}
          </div>
          <p className="text-xs text-text-secondary">
            {activeSegmentId
              ? t('WORKSPACE.DECISION.SEGMENT_TARGET', {
                  segment: activeSegmentLabel || activeSegmentId,
                })
              : t('WORKSPACE.DECISION.SELECT_SEGMENT')}
          </p>
          <Gated reason={decideReason} className="flex gap-2">
            <div className="flex gap-2">
              <Button
                variant="primary"
                onPress={() => submitSegment('approve')}
                isDisabled={!canDecide || busy || !activeSegmentId || !checklistOk}
              >
                <Check size={16} />
                {t('DECISION.APPROVE')}
              </Button>

              <Button
                variant="danger"
                onPress={() => submitSegment('reject')}
                isDisabled={!canDecide || busy || !activeSegmentId}
              >
                <X size={16} />
                {t('DECISION.REJECT')}
              </Button>
            </div>
          </Gated>
          {!checklistOk && (
            <p className="text-xs text-warning">{t('WORKSPACE.DECISION.CHECKLIST_GATE')}</p>
          )}
        </div>
      )}

      {/* --- Whole-review flow --- */}
      <div className="space-y-2">
        <h3 className="text-sm font-semibold text-text">
          {segmented ? t('WORKSPACE.DECISION.OVERRIDE_TITLE') : t('WORKSPACE.DECISION.TITLE')}
        </h3>
        <TextArea
          value={notes}
          rows={2}
          isDisabled={!canDecide}
          placeholder={t('WORKSPACE.DECISION.NOTES_PLACEHOLDER')}
          aria-label={t('WORKSPACE.DECISION.NOTES_LABEL')}
          aria-describedby={canRequestChanges ? notesHintId : undefined}
          onChange={setNotes}
        />
        {/* The placeholder disappears as soon as typing starts, so the rule that keeps
            Request Changes disabled is also stated in text that stays visible. */}
        {canRequestChanges && (
          <p id={notesHintId} className="text-xs text-text-secondary">
            {t('WORKSPACE.DECISION.NOTES_REQUIRED')}
          </p>
        )}
        <Gated reason={decideReason}>
          <div className="flex flex-wrap gap-2">
            {allowed.includes('approve') && !segmented && (
              <Button
                variant="primary"
                onPress={() => setConfirm('approve')}
                isDisabled={!canDecide || busy || !checklistOk}
              >
                <Check size={16} />
                {t('DECISION.APPROVE')}
              </Button>
            )}
            {allowed.includes('request_changes') && (
              <Button
                variant="default"
                onPress={() => setConfirm('request_changes')}
                isDisabled={!canDecide || busy || !checklistOk || !notes.trim()}
              >
                <RefreshCw size={16} />
                {t('DECISION.REQUEST_CHANGES')}
              </Button>
            )}
            {allowed.includes('reject') && !segmented && (
              <Button
                variant="danger"
                onPress={() => setConfirm('reject')}
                isDisabled={!canDecide || busy}
              >
                <X size={16} />
                {t('DECISION.REJECT')}
              </Button>
            )}
          </div>
        </Gated>
        {decideReason && (
          <p className="text-xs text-text-secondary" data-testid="decide-reason">
            {decideReason}
          </p>
        )}
        {!checklistOk && (
          <p className="text-xs text-warning">{t('WORKSPACE.DECISION.CHECKLIST_GATE')}</p>
        )}
      </div>

      {/* --- Skip / reassign --- */}
      <div className="flex gap-2 border-t border-border pt-2">
        <Gated reason={reasonText(review.viewer?.skip)}>
          <Button variant="ghost" size="sm" onPress={() => setSkipOpen(true)} isDisabled={!canSkip}>
            <SkipForward size={14} />
            {t('WORKSPACE.DECISION.SKIP')}
          </Button>
        </Gated>
        <Gated reason={reasonText(review.viewer?.reassign)}>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => setReassignOpen(true)}
            isDisabled={!canReassign}
          >
            <UserPlus size={14} />
            {t('WORKSPACE.DECISION.REASSIGN')}
          </Button>
        </Gated>
        <Gated reason={reasonText(review.viewer?.reassign)}>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => setMoveOpen(true)}
            isDisabled={!canReassign || moveOptions.length === 0}
          >
            <ArrowRightLeft size={14} />
            {t('WORKSPACE.DECISION.MOVE')}
          </Button>
        </Gated>
      </div>

      {/* --- Confirmation dialog (whole-review) --- */}
      <Dialog
        isOpen={confirm !== null}
        onClose={() => setConfirm(null)}
        size="sm"
        aria-label={t('WORKSPACE.DECISION.CONFIRM_TITLE')}
      >
        <h2 className="mb-2 text-base font-semibold text-text">
          {t('WORKSPACE.DECISION.CONFIRM_TITLE')}
        </h2>
        <p className="text-sm text-text">
          {confirm &&
            t('WORKSPACE.DECISION.CONFIRM_BODY', {
              action: t(`DECISION.${confirm.toUpperCase()}`),
            })}
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setConfirm(null)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={busy}
            onPress={() => confirm && submitWhole(confirm)}
          >
            {t('common:ACTIONS.CONFIRM')}
          </Button>
        </div>
      </Dialog>

      {/* --- Skip dialog (required reason) --- */}
      <Dialog
        isOpen={skipOpen}
        onClose={() => setSkipOpen(false)}
        size="sm"
        aria-label={t('WORKSPACE.DECISION.SKIP_TITLE')}
      >
        <h2 className="mb-2 text-base font-semibold text-text">
          {t('WORKSPACE.DECISION.SKIP_TITLE')}
        </h2>
        <TextArea
          value={skipReason}
          rows={3}
          placeholder={t('WORKSPACE.DECISION.SKIP_REASON_PLACEHOLDER')}
          aria-label={t('WORKSPACE.DECISION.SKIP_REASON_LABEL')}
          onChange={setSkipReason}
        />
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setSkipOpen(false)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={!skipReason.trim() || skipReview.isPending}
            onPress={() =>
              skipReview.mutate(
                { reason: skipReason.trim() },
                {
                  onSuccess: () => {
                    setSkipOpen(false);
                    setSkipReason('');
                    toast.success(t('WORKSPACE.DECISION.SKIPPED'));
                    onDecided?.();
                  },
                  onError: () => toast.error(t('WORKSPACE.DECISION.SKIP_FAILED')),
                }
              )
            }
          >
            {t('WORKSPACE.DECISION.SKIP')}
          </Button>
        </div>
      </Dialog>

      {/* --- Reassign dialog --- */}
      <Dialog
        isOpen={reassignOpen}
        onClose={() => setReassignOpen(false)}
        size="sm"
        aria-label={t('WORKSPACE.DECISION.REASSIGN_TITLE')}
      >
        <h2 className="mb-2 text-base font-semibold text-text">
          {t('WORKSPACE.DECISION.REASSIGN_TITLE')}
        </h2>
        <div className="space-y-3">
          <p className="text-xs text-text-secondary">{t('WORKSPACE.DECISION.REASSIGN_HINT')}</p>
          {/* Friendly-name picker (not a raw-id input); the server enforces assignability. */}
          {usersFailed && (
            // Say why the picker is empty instead of offering an empty list.
            <p className="text-xs text-text-secondary" role="alert">
              {t('REQUEST.FORM.USERS_LOAD_FAILED')}
            </p>
          )}
          <Select<{ id: string; label: string }>
            label={t('WORKSPACE.DECISION.REASSIGN_TARGET')}
            items={userOptions}
            selectedKey={reassignTarget || null}
            onSelectionChange={(key) => setReassignTarget(key ? String(key) : '')}
            placeholder={t('WORKSPACE.DECISION.REASSIGN_USER_PLACEHOLDER')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setReassignOpen(false)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="outline"
            isDisabled={reassignReview.isPending || review.assignees.length === 0}
            onPress={() => reassign([], 'WORKSPACE.DECISION.RETURNED_TO_QUEUE')}
          >
            {t('WORKSPACE.DECISION.RETURN_TO_QUEUE')}
          </Button>
          <Button
            variant="primary"
            isDisabled={!reassignTarget.trim() || reassignReview.isPending}
            onPress={() =>
              reassign(handedOn(reassignTarget.trim()), 'WORKSPACE.DECISION.REASSIGNED')
            }
          >
            {t('WORKSPACE.DECISION.REASSIGN')}
          </Button>
        </div>
      </Dialog>

      {/* --- Move dialog: another queue, unassigned --- */}
      <Dialog
        isOpen={moveOpen}
        onClose={() => setMoveOpen(false)}
        size="sm"
        aria-label={t('WORKSPACE.DECISION.MOVE_TITLE')}
      >
        <h2 className="mb-2 text-base font-semibold text-text">
          {t('WORKSPACE.DECISION.MOVE_TITLE')}
        </h2>
        <p className="mb-3 text-xs text-text-secondary">{t('WORKSPACE.DECISION.MOVE_HINT')}</p>
        <Select<{ id: string; label: string }>
          label={t('WORKSPACE.DECISION.MOVE_TARGET')}
          items={moveOptions}
          selectedKey={moveTarget || null}
          onSelectionChange={(key) => setMoveTarget(key ? String(key) : '')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setMoveOpen(false)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={!moveTarget || moveReview.isPending}
            onPress={() =>
              moveReview.mutate(
                { reviewId: review.reviewId, queueId: moveTarget, expectedVersion: review.version },
                {
                  onSuccess: () => {
                    setMoveOpen(false);
                    setMoveTarget('');
                    toast.success(t('WORKSPACE.DECISION.MOVED'));
                    onDecided?.();
                  },
                  onError: () => toast.error(t('WORKSPACE.DECISION.MOVE_FAILED')),
                }
              )
            }
          >
            {t('WORKSPACE.DECISION.MOVE')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}
