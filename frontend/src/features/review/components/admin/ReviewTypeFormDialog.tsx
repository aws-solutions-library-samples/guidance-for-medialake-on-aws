/**
 * ReviewTypeFormDialog — create / edit a review type.
 *
 * Create mode mints a new type; edit mode targets an existing one. Built-in
 * (`isSystem`) types are deactivate-only: every field except the
 * active toggle is disabled and the backend honors only `isActive`. The type id
 * is immutable after creation — shown read-only in edit mode, never
 * editable.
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
  Switch,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { useCreateReviewType, useReviewQueues, useUpdateReviewType } from '../../api';
import type {
  ChecklistItem,
  ReviewDecision,
  ReviewPriority,
  ReviewType,
  ReviewTypeInput,
} from '../../types/review';
import { ChecklistEditor } from './ChecklistEditor';
import { MAX_GRACE_HOURS, graceInvalid } from '../../utils/queues';

export interface ReviewTypeFormDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The type being edited, or `null`/`undefined` to create a new one. */
  reviewType?: ReviewType | null;
}

const PRIORITY_OPTIONS: ReviewPriority[] = ['urgent', 'high', 'normal', 'low'];
const DECISION_OPTIONS: ReviewDecision[] = ['approve', 'reject', 'request_changes'];

interface FormState {
  name: string;
  description: string;
  defaultSlaHours: string;
  defaultPriority: ReviewPriority;
  allowedDecisions: ReviewDecision[];
  requiresChecklist: boolean;
  checklistItems: ChecklistItem[];
  maxRevisionCycles: string;
  isActive: boolean;
  /** '' means General. */
  defaultQueueId: string;
  /** '' defers to the queue's grace, then 24 h. */
  overdueGraceHours: string;
}

function initialState(reviewType?: ReviewType | null): FormState {
  return {
    name: reviewType?.name ?? '',
    description: reviewType?.description ?? '',
    defaultSlaHours: String(reviewType?.defaultSlaHours ?? 24),
    defaultPriority: reviewType?.defaultPriority ?? 'normal',
    allowedDecisions: reviewType?.allowedDecisions ?? [...DECISION_OPTIONS],
    requiresChecklist: reviewType?.requiresChecklist ?? false,
    checklistItems: reviewType?.checklistItems ?? [],
    maxRevisionCycles: String(reviewType?.maxRevisionCycles ?? 10),
    isActive: reviewType?.isActive ?? true,
    defaultQueueId: reviewType?.defaultQueueId ?? '',
    overdueGraceHours:
      reviewType?.overdueGraceHours == null ? '' : String(reviewType.overdueGraceHours),
  };
}

interface FieldErrors {
  name?: string;
  allowedDecisions?: string;
  defaultSlaHours?: string;
  maxRevisionCycles?: string;
  checklist?: string;
  overdueGraceHours?: string;
}

export function ReviewTypeFormDialog({ isOpen, onClose, reviewType }: ReviewTypeFormDialogProps) {
  const { t } = useI18n(['review', 'common']);
  const createType = useCreateReviewType();
  const updateType = useUpdateReviewType();
  const { data: queues } = useReviewQueues({ enabled: isOpen });
  const queueOptions = useMemo(
    () => [
      { id: '', label: t('ADMIN.TYPES.FORM.DEFAULT_QUEUE_GENERAL') },
      ...(queues ?? []).map((q) => ({ id: q.queueId, label: q.name })),
    ],
    [queues, t]
  );

  const isEdit = !!reviewType;
  const isSystem = reviewType?.isSystem ?? false;
  /** Built-in types: only the active toggle, default queue and grace are editable. */
  const fieldsLocked = isSystem;

  const [form, setForm] = useState<FormState>(() => initialState(reviewType));
  const [errors, setErrors] = useState<FieldErrors>({});

  // Re-seed the form whenever the dialog opens or the target type changes.
  /* eslint-disable react-hooks/set-state-in-effect -- Intentional: re-seed the form from props when the dialog opens or the target type changes */
  useEffect(() => {
    if (isOpen) {
      setForm(initialState(reviewType));
      setErrors({});
    }
  }, [isOpen, reviewType]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const set = useCallback(<K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
  }, []);

  const priorityLabel = useCallback(
    (priority: ReviewPriority) => t(`PRIORITY.${priority.toUpperCase()}` as const),
    [t]
  );

  const priorityOptions = useMemo(
    () => PRIORITY_OPTIONS.map((id) => ({ id, label: priorityLabel(id) })),
    [priorityLabel]
  );

  const validate = useCallback((): FieldErrors => {
    const next: FieldErrors = {};
    if (!form.name.trim()) next.name = t('common:VALIDATION.REQUIRED');
    if (form.allowedDecisions.length === 0) {
      next.allowedDecisions = t('ADMIN.TYPES.FORM.DECISIONS_REQUIRED');
    }
    const sla = Number(form.defaultSlaHours);
    if (!form.defaultSlaHours || Number.isNaN(sla) || sla <= 0) {
      next.defaultSlaHours = t('ADMIN.TYPES.FORM.SLA_INVALID');
    }
    const cycles = Number(form.maxRevisionCycles);
    if (
      !form.maxRevisionCycles ||
      Number.isNaN(cycles) ||
      cycles < 0 ||
      !Number.isInteger(cycles)
    ) {
      next.maxRevisionCycles = t('ADMIN.TYPES.FORM.CYCLES_INVALID');
    }
    if (form.requiresChecklist && form.checklistItems.some((item) => !item.label.trim())) {
      next.checklist = t('ADMIN.TYPES.FORM.CHECKLIST_LABEL_REQUIRED');
    }
    if (graceInvalid(form.overdueGraceHours)) {
      next.overdueGraceHours = t('ADMIN.QUEUES.FORM.GRACE_INVALID', { max: MAX_GRACE_HOURS });
    }
    return next;
  }, [form, t]);

  const isPending = createType.isPending || updateType.isPending;

  const handleSubmit = useCallback(() => {
    // Built-in types: only the active flag, default queue and grace change.
    if (!fieldsLocked) {
      const validationErrors = validate();
      if (Object.keys(validationErrors).length > 0) {
        setErrors(validationErrors);
        return;
      }
    } else if (graceInvalid(form.overdueGraceHours)) {
      setErrors({
        overdueGraceHours: t('ADMIN.QUEUES.FORM.GRACE_INVALID', { max: MAX_GRACE_HOURS }),
      });
      return;
    }
    setErrors({});

    const payload: ReviewTypeInput = {
      name: form.name.trim(),
      description: form.description.trim(),
      defaultSlaHours: Number(form.defaultSlaHours),
      defaultPriority: form.defaultPriority,
      allowedDecisions: form.allowedDecisions,
      requiresChecklist: form.requiresChecklist,
      checklistItems: form.requiresChecklist ? form.checklistItems : [],
      maxRevisionCycles: Number(form.maxRevisionCycles),
      isActive: form.isActive,
      defaultQueueId: form.defaultQueueId || null,
      overdueGraceHours:
        form.overdueGraceHours.trim() === '' ? null : Number(form.overdueGraceHours),
    };

    const onError = (error: unknown) => {
      logger.error('[ReviewTypeFormDialog] Save failed', { error });
      toast.error(t('ADMIN.TYPES.TOAST.SAVE_FAILED'));
    };

    if (isEdit && reviewType) {
      updateType.mutate(
        { typeId: reviewType.typeId, data: payload },
        {
          onSuccess: () => {
            toast.success(t('ADMIN.TYPES.TOAST.UPDATED'));
            onClose();
          },
          onError,
        }
      );
    } else {
      createType.mutate(payload, {
        onSuccess: () => {
          toast.success(t('ADMIN.TYPES.TOAST.CREATED'));
          onClose();
        },
        onError,
      });
    }
  }, [fieldsLocked, validate, form, isEdit, reviewType, updateType, createType, onClose, t]);

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={isEdit ? t('ADMIN.TYPES.EDIT_TITLE') : t('ADMIN.TYPES.CREATE_TITLE')}
    >
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {isEdit ? t('ADMIN.TYPES.EDIT_TITLE') : t('ADMIN.TYPES.CREATE_TITLE')}
      </h2>

      {fieldsLocked && (
        <p
          className="mt-2 rounded-lg border border-border/60 bg-surface/40 px-3 py-2 text-xs text-[var(--color-text-secondary)]"
          data-testid="system-type-notice"
        >
          {t('ADMIN.TYPES.SYSTEM_NOTICE')}
        </p>
      )}

      <div className="mt-4 max-h-[60vh] space-y-4 overflow-y-auto pr-1">
        {isEdit && (
          <Input
            label={t('ADMIN.TYPES.FORM.TYPE_ID')}
            value={reviewType?.typeId ?? ''}
            isDisabled
            isReadOnly
          />
        )}

        <div>
          <Input
            label={t('ADMIN.TYPES.FORM.NAME')}
            placeholder={t('ADMIN.TYPES.FORM.NAME_PLACEHOLDER')}
            value={form.name}
            onChange={(value) => set('name', value)}
            isDisabled={fieldsLocked}
            isInvalid={!!errors.name}
          />
          {errors.name && <p className="mt-1 text-xs text-danger">{errors.name}</p>}
        </div>

        <TextArea
          label={t('ADMIN.TYPES.FORM.DESCRIPTION')}
          placeholder={t('ADMIN.TYPES.FORM.DESCRIPTION_PLACEHOLDER')}
          value={form.description}
          onChange={(value) => set('description', value)}
          isDisabled={fieldsLocked}
          rows={2}
        />

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div>
            <Input
              label={t('ADMIN.TYPES.FORM.SLA_HOURS')}
              type="number"
              value={form.defaultSlaHours}
              onChange={(value) => set('defaultSlaHours', value)}
              isDisabled={fieldsLocked}
              isInvalid={!!errors.defaultSlaHours}
            />
            {errors.defaultSlaHours && (
              <p className="mt-1 text-xs text-danger">{errors.defaultSlaHours}</p>
            )}
          </div>

          <Select
            label={t('ADMIN.TYPES.FORM.DEFAULT_PRIORITY')}
            items={priorityOptions}
            selectedKey={form.defaultPriority}
            onSelectionChange={(key) => set('defaultPriority', key as ReviewPriority)}
            className={fieldsLocked ? 'pointer-events-none opacity-50' : undefined}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>

        <div>
          <CheckboxGroup
            label={t('ADMIN.TYPES.FORM.ALLOWED_DECISIONS')}
            value={form.allowedDecisions}
            onChange={(value) => set('allowedDecisions', value as ReviewDecision[])}
            isDisabled={fieldsLocked}
          >
            {DECISION_OPTIONS.map((decision) => (
              <Checkbox key={decision} value={decision}>
                {t(`DECISION.${decision.toUpperCase()}` as const)}
              </Checkbox>
            ))}
          </CheckboxGroup>
          {errors.allowedDecisions && (
            <p className="mt-1 text-xs text-danger">{errors.allowedDecisions}</p>
          )}
        </div>

        <div>
          <Input
            label={t('ADMIN.TYPES.FORM.MAX_REVISION_CYCLES')}
            type="number"
            value={form.maxRevisionCycles}
            onChange={(value) => set('maxRevisionCycles', value)}
            isDisabled={fieldsLocked}
            isInvalid={!!errors.maxRevisionCycles}
          />
          {errors.maxRevisionCycles && (
            <p className="mt-1 text-xs text-danger">{errors.maxRevisionCycles}</p>
          )}
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Select
            label={t('ADMIN.TYPES.FORM.DEFAULT_QUEUE')}
            items={queueOptions}
            selectedKey={form.defaultQueueId}
            onSelectionChange={(key) => set('defaultQueueId', key ? String(key) : '')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <div>
            <Input
              label={t('ADMIN.QUEUES.FORM.GRACE')}
              type="number"
              value={form.overdueGraceHours}
              onChange={(value) => set('overdueGraceHours', value)}
              isInvalid={!!errors.overdueGraceHours}
            />
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {errors.overdueGraceHours ?? t('ADMIN.TYPES.FORM.GRACE_HINT')}
            </p>
          </div>
        </div>

        <Switch
          isSelected={form.requiresChecklist}
          onChange={(isSelected) => set('requiresChecklist', isSelected)}
          isDisabled={fieldsLocked}
        >
          {t('ADMIN.TYPES.FORM.REQUIRES_CHECKLIST')}
        </Switch>

        {form.requiresChecklist && (
          <div>
            <p className="mb-2 text-sm font-medium text-[var(--color-text)]">
              {t('ADMIN.TYPES.FORM.CHECKLIST_ITEMS')}
            </p>
            <ChecklistEditor
              items={form.checklistItems}
              onChange={(items) => set('checklistItems', items)}
              disabled={fieldsLocked}
            />
            {errors.checklist && <p className="mt-1 text-xs text-danger">{errors.checklist}</p>}
          </div>
        )}

        <Switch isSelected={form.isActive} onChange={(isSelected) => set('isActive', isSelected)}>
          {t('ADMIN.TYPES.FORM.ACTIVE')}
        </Switch>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={isPending}>
          {t('common:ACTIONS.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
