/**
 * QueueFormDialog — create a queue, or edit its settings.
 *
 * Name, description, claim lease (5–480 minutes) and overdue grace (0–720 hours; empty
 * defers to the review type, then 24 h). A system queue (General, Identity) keeps its
 * name; its lease and grace stay editable. Updates are version-guarded: a 409 means
 * someone else changed the queue, and the dialog asks the admin to reload. Members are
 * managed in {@link QueueMembersDialog}.
 */

import { useCallback, useEffect, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input, TextArea, toast } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { useCreateReviewQueue, useUpdateReviewQueue } from '../../api';
import type { ReviewQueue } from '../../types/review';
import {
  MAX_GRACE_HOURS,
  MAX_LEASE_MINUTES,
  MIN_LEASE_MINUTES,
  validateQueueForm,
  type QueueFormErrors,
  type QueueFormValues,
} from '../../utils/queues';

export interface QueueFormDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The queue being edited, or `null`/`undefined` to create a new one. */
  queue?: ReviewQueue | null;
}

type FormState = QueueFormValues;

function initialState(queue?: ReviewQueue | null): FormState {
  return {
    name: queue?.name ?? '',
    description: queue?.description ?? '',
    lease: String(queue?.claimLeaseMinutes ?? 30),
    grace: queue?.overdueGraceHours == null ? '' : String(queue.overdueGraceHours),
  };
}

export function QueueFormDialog({ isOpen, onClose, queue }: QueueFormDialogProps) {
  const { t } = useI18n(['review', 'common']);
  const createQueue = useCreateReviewQueue();
  const updateQueue = useUpdateReviewQueue();

  const isEdit = !!queue;
  const isSystem = queue?.isSystem ?? false;

  const [form, setForm] = useState<FormState>(() => initialState(queue));
  const [errors, setErrors] = useState<QueueFormErrors>({});

  /* eslint-disable react-hooks/set-state-in-effect -- Intentional: re-seed the form from props when the dialog opens or the target queue changes */
  useEffect(() => {
    if (isOpen) {
      setForm(initialState(queue));
      setErrors({});
    }
  }, [isOpen, queue]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const set = useCallback(<K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
  }, []);

  const isPending = createQueue.isPending || updateQueue.isPending;

  const handleSubmit = useCallback(() => {
    const { input, errors: found } = validateQueueForm(
      form,
      t('common:VALIDATION.REQUIRED'),
      t('ADMIN.QUEUES.FORM.LEASE_INVALID', { min: MIN_LEASE_MINUTES, max: MAX_LEASE_MINUTES }),
      t('ADMIN.QUEUES.FORM.GRACE_INVALID', { max: MAX_GRACE_HOURS })
    );
    setErrors(found);
    if (!input) return;

    const onError = (error: unknown) => {
      logger.error('[QueueFormDialog] Save failed', { error });
      const status = (error as { status?: number }).status;
      toast.error(
        t(status === 409 ? 'ADMIN.QUEUES.TOAST.STALE' : 'ADMIN.QUEUES.TOAST.SAVE_FAILED')
      );
    };
    if (isEdit && queue) {
      updateQueue.mutate(
        { queueId: queue.queueId, data: { ...input, expectedVersion: queue.version } },
        {
          onSuccess: () => {
            toast.success(t('ADMIN.QUEUES.TOAST.UPDATED'));
            onClose();
          },
          onError,
        }
      );
    } else {
      createQueue.mutate(input, {
        onSuccess: () => {
          toast.success(t('ADMIN.QUEUES.TOAST.CREATED'));
          onClose();
        },
        onError,
      });
    }
  }, [form, isEdit, queue, createQueue, updateQueue, onClose, t]);

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      aria-label={isEdit ? t('ADMIN.QUEUES.EDIT_TITLE') : t('ADMIN.QUEUES.CREATE_TITLE')}
    >
      <h2 className="mb-4 text-lg font-semibold text-[var(--color-text)]">
        {isEdit ? t('ADMIN.QUEUES.EDIT_TITLE') : t('ADMIN.QUEUES.CREATE_TITLE')}
      </h2>
      <div className="space-y-4">
        <div>
          <Input
            label={t('ADMIN.QUEUES.FORM.NAME')}
            value={form.name}
            onChange={(value) => set('name', value)}
            isDisabled={isSystem}
            isInvalid={!!errors.name}
          />
          {isSystem && (
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {t('ADMIN.QUEUES.FORM.SYSTEM_NAME_HINT')}
            </p>
          )}
          {errors.name && <p className="mt-1 text-xs text-danger">{errors.name}</p>}
        </div>
        <TextArea
          label={t('ADMIN.QUEUES.FORM.DESCRIPTION')}
          value={form.description}
          onChange={(value) => set('description', value)}
          rows={2}
        />
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div>
            <Input
              label={t('ADMIN.QUEUES.FORM.LEASE')}
              type="number"
              value={form.lease}
              onChange={(value) => set('lease', value)}
              isInvalid={!!errors.lease}
            />
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {errors.lease ?? t('ADMIN.QUEUES.FORM.LEASE_HINT')}
            </p>
          </div>
          <div>
            <Input
              label={t('ADMIN.QUEUES.FORM.GRACE')}
              type="number"
              value={form.grace}
              onChange={(value) => set('grace', value)}
              isInvalid={!!errors.grace}
            />
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {errors.grace ?? t('ADMIN.QUEUES.FORM.GRACE_HINT')}
            </p>
          </div>
        </div>
      </div>
      <div className="mt-6 flex justify-end gap-2">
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
