/**
 * FilterFormDialog — create or edit a saved filter.
 *
 * A filter is a saved search over the reviews the caller can see: by review type,
 * priority, queue, status and assignee (anyone, me, or waiting in a queue). Private
 * filters belong to their owner; shared ones are visible to everyone and only admins
 * create or change them. Updates are version-guarded (409 asks to reload).
 */

import { useCallback, useEffect, useState } from 'react';
import { usePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  CheckboxGroup,
  Dialog,
  Input,
  Radio,
  RadioGroup,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import {
  useCreateReviewFilter,
  useReviewQueues,
  useReviewTypes,
  useUpdateReviewFilter,
} from '../../api';
import type {
  FilterAssignee,
  FilterCriteria,
  FilterInput,
  ReviewFilter,
  ReviewPriority,
  ReviewStatus,
} from '../../types/review';

const PRIORITIES: ReviewPriority[] = ['urgent', 'high', 'normal', 'low'];
const STATUSES: ReviewStatus[] = [
  'pending',
  'in_progress',
  'changes_requested',
  'approved',
  'partially_approved',
  'rejected',
  'timed_out',
  'cancelled',
];
const ASSIGNEES: FilterAssignee[] = ['any', 'me', 'unassigned'];

export interface FilterFormDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The filter being edited, or `null`/`undefined` to create a new one. */
  filter?: ReviewFilter | null;
}

interface FormState {
  name: string;
  description: string;
  visibility: 'private' | 'shared';
  criteria: FilterCriteria;
}

const EMPTY_CRITERIA: FilterCriteria = {
  reviewTypes: [],
  priorities: [],
  queueIds: [],
  statuses: [],
  assignee: 'any',
};

function initialState(filter?: ReviewFilter | null): FormState {
  return {
    name: filter?.name ?? '',
    description: filter?.description ?? '',
    visibility: filter?.visibility ?? 'private',
    criteria: { ...EMPTY_CRITERIA, ...(filter?.criteria ?? {}) },
  };
}

export function FilterFormDialog({ isOpen, onClose, filter }: FilterFormDialogProps) {
  const { t } = useI18n(['review', 'common']);
  const { can } = usePermission();
  const isAdmin = can('manage', 'Review');
  const create = useCreateReviewFilter();
  const update = useUpdateReviewFilter();
  const { data: types } = useReviewTypes();
  const { data: queues } = useReviewQueues({ enabled: isOpen });

  const [form, setForm] = useState<FormState>(() => initialState(filter));
  const [nameError, setNameError] = useState<string | null>(null);

  /* eslint-disable react-hooks/set-state-in-effect -- Intentional: re-seed the form from props when the dialog opens or the target filter changes */
  useEffect(() => {
    if (isOpen) {
      setForm(initialState(filter));
      setNameError(null);
    }
  }, [isOpen, filter]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const setCriteria = useCallback(
    <K extends keyof FilterCriteria>(key: K, value: FilterCriteria[K]) =>
      setForm((prev) => ({ ...prev, criteria: { ...prev.criteria, [key]: value } })),
    []
  );

  const save = () => {
    if (!form.name.trim()) {
      setNameError(t('common:VALIDATION.REQUIRED'));
      return;
    }
    const input: FilterInput = {
      name: form.name.trim(),
      description: form.description.trim(),
      visibility: form.visibility,
      criteria: form.criteria,
    };
    const onError = (error: unknown) => {
      logger.error('[FilterFormDialog] Save failed', { error });
      const status = (error as { status?: number }).status;
      toast.error(
        t(status === 409 ? 'ADMIN.FILTERS.TOAST.STALE' : 'ADMIN.FILTERS.TOAST.SAVE_FAILED')
      );
    };
    const done = (key: string) => () => {
      toast.success(t(key));
      onClose();
    };
    if (filter) {
      update.mutate(
        { filterId: filter.filterId, data: { ...input, expectedVersion: filter.version } },
        { onSuccess: done('ADMIN.FILTERS.TOAST.UPDATED'), onError }
      );
    } else {
      create.mutate(input, { onSuccess: done('ADMIN.FILTERS.TOAST.CREATED'), onError });
    }
  };

  const title = filter ? t('ADMIN.FILTERS.EDIT') : t('ADMIN.FILTERS.CREATE');
  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={title}>
      <h2 className="mb-4 text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <div className="space-y-4">
        <div>
          <Input
            label={t('ADMIN.FILTERS.FORM.NAME')}
            value={form.name}
            onChange={(value) => setForm((prev) => ({ ...prev, name: value }))}
            isInvalid={!!nameError}
          />
          {nameError && <p className="mt-1 text-xs text-danger">{nameError}</p>}
        </div>
        <TextArea
          label={t('ADMIN.FILTERS.FORM.DESCRIPTION')}
          value={form.description}
          onChange={(value) => setForm((prev) => ({ ...prev, description: value }))}
          rows={2}
        />
        {isAdmin && (
          <RadioGroup
            label={t('ADMIN.FILTERS.FORM.VISIBILITY')}
            value={form.visibility}
            onChange={(value) =>
              setForm((prev) => ({ ...prev, visibility: value as 'private' | 'shared' }))
            }
          >
            <Radio value="private">{t('ADMIN.FILTERS.FORM.PRIVATE')}</Radio>
            <Radio value="shared">{t('ADMIN.FILTERS.FORM.SHARED')}</Radio>
          </RadioGroup>
        )}
        <RadioGroup
          label={t('ADMIN.FILTERS.FORM.ASSIGNEE')}
          value={form.criteria.assignee}
          onChange={(value) => setCriteria('assignee', value as FilterAssignee)}
        >
          {ASSIGNEES.map((a) => (
            <Radio key={a} value={a}>
              {t(`ADMIN.FILTERS.FORM.ASSIGNEE_${a.toUpperCase()}`)}
            </Radio>
          ))}
        </RadioGroup>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <CheckboxGroup
            label={t('ADMIN.FILTERS.FORM.QUEUES')}
            value={form.criteria.queueIds}
            onChange={(value) => setCriteria('queueIds', value)}
          >
            {(queues ?? []).map((q) => (
              <Checkbox key={q.queueId} value={q.queueId}>
                {q.name}
              </Checkbox>
            ))}
          </CheckboxGroup>
          <CheckboxGroup
            label={t('ADMIN.FILTERS.FORM.TYPES')}
            value={form.criteria.reviewTypes}
            onChange={(value) => setCriteria('reviewTypes', value)}
          >
            {(types ?? []).map((type) => (
              <Checkbox key={type.typeId} value={type.typeId}>
                {type.name}
              </Checkbox>
            ))}
          </CheckboxGroup>
          <CheckboxGroup
            label={t('ADMIN.FILTERS.FORM.PRIORITIES')}
            value={form.criteria.priorities}
            onChange={(value) => setCriteria('priorities', value as ReviewPriority[])}
          >
            {PRIORITIES.map((p) => (
              <Checkbox key={p} value={p}>
                {t(`PRIORITY.${p.toUpperCase()}`)}
              </Checkbox>
            ))}
          </CheckboxGroup>
          <CheckboxGroup
            label={t('ADMIN.FILTERS.FORM.STATUSES')}
            value={form.criteria.statuses}
            onChange={(value) => setCriteria('statuses', value as ReviewStatus[])}
          >
            {STATUSES.map((s) => (
              <Checkbox key={s} value={s}>
                {t(`STATUS.${s.toUpperCase()}`)}
              </Checkbox>
            ))}
          </CheckboxGroup>
        </div>
        <p className="text-xs text-[var(--color-text-secondary)]">{t('ADMIN.FILTERS.FORM.HINT')}</p>
      </div>
      <div className="mt-6 flex justify-end gap-2">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={save} isDisabled={create.isPending || update.isPending}>
          {t('common:ACTIONS.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
