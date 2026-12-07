/**
 * RequestReviewDialog — the Request Review creation modal.
 *
 * Fields: review type (active types), queue (the type's default unless picked),
 * optional assignees (with nobody named the review waits in its queue), priority, due date
 * (manual or the type default preview), instructions, and an OPTIONAL segment
 * definition editor whose shape adapts to the asset type. The asset
 * owner is excluded from the assignee picker; the backend still 422s
 * `SELF_REVIEW_FORBIDDEN` / `NO_VALID_REVIEWERS` as the authoritative backstop,
 * which we surface as a friendly inline message.
 *
 * On a 409 `DUPLICATE_REVIEW` the parent opens {@link DuplicateReviewDialog};
 * "Create anyway" re-submits with `allowDuplicate: true`.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  CheckboxGroup,
  Dialog,
  Input,
  Select,
  SelectItem,
  Spinner,
  TextArea,
  toast,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { API_ERROR_CODES, type ApiError } from '@/shared/api';
import { useAuthUser } from '@/features/auth';
import { logger } from '@/utils/logger';
import {
  useCreateReviewRequest,
  useReviewDirectory,
  useReviewQueues,
  useReviewTypes,
} from '../../api';
import type {
  CreateReviewInput,
  DuplicateReviewDetails,
  Review,
  ReviewPriority,
  ReviewSubjectInput,
  ReviewType,
} from '../../types/review';
import { DuplicateReviewDialog } from './DuplicateReviewDialog';
import { SegmentEditor } from './SegmentEditor';
import {
  draftsToSubjects,
  newDraftSegment,
  segmentModeForAssetType,
  validateDraftSegment,
  type DraftSegment,
} from './segmentAnchors';

export interface RequestReviewDialogProps {
  isOpen: boolean;
  onClose: () => void;
  assetId: string;
  assetType?: string | null;
  /** Asset owner (creator) — excluded from the assignee picker. */
  ownerId?: string | null;
  /**
   * Subjects fixed by the caller (for example a crop plan pinned to its version). When
   * given they are sent as is and the segment picker is hidden.
   */
  fixedSubjects?: ReviewSubjectInput[];
  /** Called with the created review, before the dialog closes. */
  onCreated?: (review: Review) => void | Promise<void>;
}

const PRIORITY_OPTIONS: ReviewPriority[] = ['urgent', 'high', 'normal', 'low'];

export function RequestReviewDialog({
  isOpen,
  onClose,
  assetId,
  assetType,
  ownerId,
  fixedSubjects,
  onCreated,
}: RequestReviewDialogProps) {
  const { t } = useI18n(['review', 'common']);
  const currentUser = useAuthUser();
  const { data: types, isLoading: typesLoading } = useReviewTypes();
  // People and teams from the review directory: answered for any role that can read
  // reviews, unlike the admin user/team lists (which returned 403 for editors).
  const {
    data: directory,
    isLoading: directoryLoading,
    isError: usersFailed,
  } = useReviewDirectory({ enabled: isOpen });
  const usersLoading = directoryLoading;
  const createReview = useCreateReviewRequest();
  // Only queues the requester can see are offered; the type's default queue is always
  // available as "Default", which is how a requester outside every queue still routes work.
  const { data: queues } = useReviewQueues({ enabled: isOpen });

  const segmentMode = useMemo(() => segmentModeForAssetType(assetType), [assetType]);

  // Form state
  const [typeId, setTypeId] = useState('');
  const [queueId, setQueueId] = useState('');
  const [assignees, setAssignees] = useState<string[]>([]);
  const [priority, setPriority] = useState<ReviewPriority | ''>('');
  const [dueAt, setDueAt] = useState('');
  const [instructions, setInstructions] = useState('');
  const [segments, setSegments] = useState<DraftSegment[]>([]);
  const [showSegments, setShowSegments] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Duplicate (409) flow
  const [duplicateOpen, setDuplicateOpen] = useState(false);
  const [duplicateDetails, setDuplicateDetails] = useState<DuplicateReviewDetails | null>(null);

  const resetForm = useCallback(() => {
    setTypeId('');
    setQueueId('');
    setAssignees([]);
    setPriority('');
    setDueAt('');
    setInstructions('');
    setSegments([]);
    setShowSegments(false);
    setFormError(null);
    setDuplicateOpen(false);
    setDuplicateDetails(null);
  }, []);

  /* eslint-disable react-hooks/set-state-in-effect -- Intentional: reset the form state each time the dialog opens */
  useEffect(() => {
    if (isOpen) resetForm();
  }, [isOpen, resetForm]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const activeTypes = useMemo(() => (types ?? []).filter((type) => type.isActive), [types]);

  const selectedType = useMemo<ReviewType | undefined>(
    () => activeTypes.find((type) => type.typeId === typeId),
    [activeTypes, typeId]
  );

  // Owner (and current user, who is the requester) excluded from assignees.
  const assignableUsers = useMemo(() => {
    const excluded = new Set([ownerId, currentUser?.id].filter(Boolean) as string[]);
    return (directory?.users ?? []).filter((user) => !excluded.has(user.id));
  }, [directory, ownerId, currentUser?.id]);

  const priorityOptions = useMemo(
    () =>
      PRIORITY_OPTIONS.map((id) => ({
        id,
        label: t(`PRIORITY.${id.toUpperCase()}` as const),
      })),
    [t]
  );

  /** Preview text for the effective due date when left to the type default. */
  const dueDatePreview = useMemo(() => {
    if (dueAt) return null;
    if (!selectedType) return null;
    return t('REQUEST.FORM.DUE_DEFAULT_PREVIEW', { hours: selectedType.defaultSlaHours });
  }, [dueAt, selectedType, t]);

  const segmentErrors = useMemo(
    () => segments.map((seg) => validateDraftSegment(seg)).filter(Boolean),
    [segments]
  );

  const buildPayload = useCallback(
    (allowDuplicate: boolean): CreateReviewInput | null => {
      if (!selectedType) {
        setFormError(t('REQUEST.ERRORS.TYPE_REQUIRED'));
        return null;
      }
      if (showSegments && segmentErrors.length > 0) {
        setFormError(t('REQUEST.ERRORS.SEGMENTS_INVALID'));
        return null;
      }
      setFormError(null);

      const title = t('REQUEST.DEFAULT_TITLE', { type: selectedType.name });
      const wireSubjects = fixedSubjects
        ? fixedSubjects
        : showSegments && segments.length > 0
          ? draftsToSubjects(assetId, segments)
          : [];

      return {
        title,
        typeId: selectedType.typeId,
        assets: [{ assetId, type: assetType ?? null, subjects: wireSubjects }],
        queueId: queueId || null,
        assignees,
        priority: priority || null,
        dueAt: dueAt ? new Date(dueAt).toISOString() : null,
        instructions: instructions.trim(),
        allowDuplicate,
      };
    },
    [
      selectedType,
      queueId,
      assignees,
      showSegments,
      segmentErrors.length,
      segments,
      assetId,
      assetType,
      fixedSubjects,
      priority,
      dueAt,
      instructions,
      t,
    ]
  );

  const handleError = useCallback(
    (error: ApiError, payload: CreateReviewInput) => {
      // Duplicate: open the duplicate dialog with any surfaced details.
      if (error.status === 409 || error.code === API_ERROR_CODES.CONFLICT) {
        setDuplicateDetails((error.details as DuplicateReviewDetails) ?? null);
        setDuplicateOpen(true);
        return;
      }
      // Self-review / no valid reviewers → friendly inline message.
      const code = String(error.code);
      if (code === 'SELF_REVIEW_FORBIDDEN') {
        setFormError(t('REQUEST.ERRORS.SELF_REVIEW_FORBIDDEN'));
        return;
      }
      if (code === 'NO_VALID_REVIEWERS') {
        setFormError(t('REQUEST.ERRORS.NO_VALID_REVIEWERS'));
        return;
      }
      logger.error('[RequestReviewDialog] Create failed', {
        code: error.code,
        status: error.status,
      });
      setFormError(t('REQUEST.ERRORS.GENERIC'));
      void payload;
    },
    [t]
  );

  const submit = useCallback(
    (allowDuplicate: boolean) => {
      const payload = buildPayload(allowDuplicate);
      if (!payload) return;
      createReview.mutate(payload, {
        onSuccess: async (review) => {
          try {
            await onCreated?.(review);
          } catch (error) {
            logger.error('[RequestReviewDialog] onCreated failed', { error });
          }
          toast.success(t('REQUEST.TOAST.CREATED'));
          setDuplicateOpen(false);
          onClose();
        },
        onError: (error) => handleError(error, payload),
      });
    },
    [buildPayload, createReview, handleError, onClose, onCreated, t]
  );

  return (
    <>
      <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('REQUEST.TITLE')}>
        <h2 className="text-lg font-semibold text-[var(--color-text)]">{t('REQUEST.TITLE')}</h2>

        <div className="mt-4 max-h-[60vh] space-y-4 overflow-y-auto pr-1">
          {/* Review type */}
          {typesLoading ? (
            <Spinner size="sm" label={t('REQUEST.FORM.TYPE')} />
          ) : (
            <Select
              label={t('REQUEST.FORM.TYPE')}
              items={activeTypes.map((type) => ({ id: type.typeId, label: type.name }))}
              selectedKey={typeId || null}
              onSelectionChange={ignoreCleared(setTypeId)}
              placeholder={t('REQUEST.FORM.TYPE_PLACEHOLDER')}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          )}

          {/* Queue: where the review waits until someone takes it */}
          <Select
            label={t('REQUEST.FORM.QUEUE')}
            items={[
              { id: '', label: t('REQUEST.FORM.QUEUE_DEFAULT') },
              ...(queues ?? []).map((q) => ({ id: q.queueId, label: q.name })),
            ]}
            selectedKey={queueId}
            onSelectionChange={(key) => setQueueId(key ? String(key) : '')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <p className="-mt-2 text-xs text-[var(--color-text-secondary)]">
            {t('REQUEST.FORM.QUEUE_HINT')}
          </p>

          {/* Optional assignees */}
          {usersLoading ? (
            <Spinner size="sm" label={t('REQUEST.FORM.ASSIGNEES')} />
          ) : usersFailed ? (
            // A failed lookup is not "nobody is eligible": saying so blamed the asset owner
            // when the real cause was the user list being unavailable to this account.
            <p className="text-xs text-[var(--color-text-secondary)]" role="alert">
              {t('REQUEST.FORM.USERS_LOAD_FAILED')}
            </p>
          ) : assignableUsers.length === 0 ? (
            <p className="text-xs text-[var(--color-text-secondary)]">
              {t('REQUEST.FORM.NO_ASSIGNABLE_USERS')}
            </p>
          ) : (
            <div className="max-h-40 overflow-y-auto rounded-lg border border-border p-2">
              <CheckboxGroup
                label={t('REQUEST.FORM.ASSIGNEES_OPTIONAL')}
                value={assignees}
                onChange={setAssignees}
              >
                {assignableUsers.map((user) => (
                  <Checkbox key={user.id} value={user.id}>
                    {user.displayName || user.email}
                  </Checkbox>
                ))}
              </CheckboxGroup>
            </div>
          )}

          {/* Priority */}
          <Select
            label={t('REQUEST.FORM.PRIORITY')}
            items={priorityOptions}
            selectedKey={priority || null}
            onSelectionChange={(key) => setPriority(key as ReviewPriority)}
            placeholder={
              selectedType
                ? t('REQUEST.FORM.PRIORITY_DEFAULT', {
                    priority: t(`PRIORITY.${selectedType.defaultPriority.toUpperCase()}` as const),
                  })
                : t('REQUEST.FORM.PRIORITY_PLACEHOLDER')
            }
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>

          {/* Due date */}
          <div>
            <Input
              label={t('REQUEST.FORM.DUE_DATE')}
              type="datetime-local"
              value={dueAt}
              onChange={setDueAt}
            />
            {dueDatePreview && (
              <p className="mt-1 text-xs text-[var(--color-text-secondary)]">{dueDatePreview}</p>
            )}
          </div>

          {/* Instructions */}
          <TextArea
            label={t('REQUEST.FORM.INSTRUCTIONS')}
            placeholder={t('REQUEST.FORM.INSTRUCTIONS_PLACEHOLDER')}
            value={instructions}
            onChange={setInstructions}
            rows={3}
          />

          {/* Optional segments */}
          {segmentMode !== 'unsupported' && !fixedSubjects && (
            <div>
              <Checkbox
                isSelected={showSegments}
                onChange={(isSelected) => {
                  setShowSegments(isSelected);
                  if (isSelected && segments.length === 0) {
                    setSegments([newDraftSegment(segmentMode)]);
                  }
                }}
              >
                {t('REQUEST.SEGMENTS.TOGGLE')}
              </Checkbox>
              {showSegments && (
                <div className="mt-2">
                  <SegmentEditor
                    mode={segmentMode}
                    segments={segments}
                    onChange={setSegments}
                    assetId={assetId}
                  />
                </div>
              )}
            </div>
          )}

          {formError && (
            <p className="text-sm text-danger" data-testid="request-form-error">
              {formError}
            </p>
          )}
        </div>

        <div className="flex justify-end gap-2 pt-6">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() => submit(false)}
            isDisabled={createReview.isPending}
          >
            {t('REQUEST.SUBMIT')}
          </Button>
        </div>
      </Dialog>

      <DuplicateReviewDialog
        isOpen={duplicateOpen}
        onClose={() => setDuplicateOpen(false)}
        onCreateAnyway={() => submit(true)}
        details={duplicateDetails}
        isPending={createReview.isPending}
      />
    </>
  );
}
