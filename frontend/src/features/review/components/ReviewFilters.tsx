/**
 * ReviewFilters — status / type / priority Select dropdowns for narrowing the
 * queue contents. The API applies the filters (query params); there is no
 * client-side filtering.
 *
 * Selects use an "ALL" sentinel item rather than a truthy `null` key because
 * RAC's Select `selectedKey` must always be a known key. The page maps
 * `'__all'` back to `null` when updating filter state.
 */

import { Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ReviewPriority, ReviewStatus, ReviewType } from '../types/review';

const ALL = '__all';

interface ReviewFiltersProps {
  status: ReviewStatus | null;
  onStatusChange: (value: ReviewStatus | null) => void;
  priority: ReviewPriority | null;
  onPriorityChange: (value: ReviewPriority | null) => void;
  typeId: string | null;
  onTypeChange: (value: string | null) => void;
  types: ReviewType[];
}

type Option = { id: string; label: string };

export function ReviewFilters({
  status,
  onStatusChange,
  priority,
  onPriorityChange,
  typeId,
  onTypeChange,
  types,
}: ReviewFiltersProps) {
  const { t } = useI18n('review');

  const typeOptions: Option[] = [
    { id: ALL, label: t('FILTERS.ALL') },
    ...types.map((rt) => ({ id: rt.typeId, label: rt.name })),
  ];

  const statusOptions: Option[] = [
    { id: ALL, label: t('FILTERS.ALL') },
    { id: 'pending', label: t('STATUS.PENDING') },
    { id: 'in_progress', label: t('STATUS.IN_PROGRESS') },
    { id: 'approved', label: t('STATUS.APPROVED') },
    { id: 'partially_approved', label: t('STATUS.PARTIALLY_APPROVED') },
    { id: 'changes_requested', label: t('STATUS.CHANGES_REQUESTED') },
    { id: 'rejected', label: t('STATUS.REJECTED') },
    { id: 'timed_out', label: t('STATUS.TIMED_OUT') },
    { id: 'cancelled', label: t('STATUS.CANCELLED') },
  ];

  const priorityOptions: Option[] = [
    { id: ALL, label: t('FILTERS.ALL') },
    { id: 'urgent', label: t('PRIORITY.URGENT') },
    { id: 'high', label: t('PRIORITY.HIGH') },
    { id: 'normal', label: t('PRIORITY.NORMAL') },
    { id: 'low', label: t('PRIORITY.LOW') },
  ];

  return (
    <div className="flex flex-wrap items-end gap-3">
      <div className="w-[200px]">
        <Select<Option>
          label={t('FILTERS.TYPE_LABEL')}
          items={typeOptions}
          selectedKey={typeId ?? ALL}
          onSelectionChange={(key) => onTypeChange(key === ALL ? null : String(key))}
          placeholder={t('FILTERS.TYPE_PLACEHOLDER')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>

      <div className="w-[200px]">
        <Select<Option>
          label={t('FILTERS.STATUS_LABEL')}
          items={statusOptions}
          selectedKey={status ?? ALL}
          onSelectionChange={(key) => onStatusChange(key === ALL ? null : (key as ReviewStatus))}
          placeholder={t('FILTERS.STATUS_PLACEHOLDER')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>

      <div className="w-[200px]">
        <Select<Option>
          label={t('FILTERS.PRIORITY_LABEL')}
          items={priorityOptions}
          selectedKey={priority ?? ALL}
          onSelectionChange={(key) =>
            onPriorityChange(key === ALL ? null : (key as ReviewPriority))
          }
          placeholder={t('FILTERS.PRIORITY_PLACEHOLDER')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>
    </div>
  );
}
