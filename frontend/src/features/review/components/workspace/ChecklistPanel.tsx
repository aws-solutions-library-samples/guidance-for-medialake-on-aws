/**
 * ChecklistPanel — required-item gating states.
 *
 * Renders the review type's checklist items; required items are marked and the
 * panel surfaces the gating state (all required checked → decisions unblocked).
 * The checked state is ephemeral UI held by the shell and sent with the
 * decision payload; it is not persisted separately here.
 */

import { CheckCircle2, CircleAlert } from 'lucide-react';
import { Checkbox } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ReviewType } from '../../types/review';
import type { ChecklistItemState } from '../../utils/decision-logic';
import { missingRequiredChecklistItems } from '../../utils/decision-logic';

interface ChecklistPanelProps {
  reviewType: ReviewType | null;
  checklist: ChecklistItemState[];
  disabled?: boolean;
  onToggle: (itemId: string, checked: boolean) => void;
}

export function ChecklistPanel({
  reviewType,
  checklist,
  disabled = false,
  onToggle,
}: ChecklistPanelProps) {
  const { t } = useI18n('review');

  if (!reviewType || reviewType.checklistItems.length === 0) {
    return <p className="p-3 text-sm text-text-secondary">{t('WORKSPACE.CHECKLIST.NONE')}</p>;
  }

  const checkedIds = new Set(checklist.filter((c) => c.checked).map((c) => c.itemId));
  const missing = missingRequiredChecklistItems(reviewType, checklist);
  const complete = missing.length === 0;

  return (
    <div className="space-y-3 p-3">
      <div
        className={`flex items-center gap-2 text-sm ${complete ? 'text-success' : 'text-warning'}`}
        role="status"
      >
        {complete ? <CheckCircle2 size={16} /> : <CircleAlert size={16} />}
        <span>
          {complete
            ? t('WORKSPACE.CHECKLIST.COMPLETE')
            : t('WORKSPACE.CHECKLIST.INCOMPLETE', { count: missing.length })}
        </span>
      </div>

      <ul className="space-y-2">
        {reviewType.checklistItems.map((item) => (
          <li key={item.id} className="flex items-start gap-2">
            <Checkbox
              isSelected={checkedIds.has(item.id)}
              isDisabled={disabled}
              onChange={(checked) => onToggle(item.id, checked)}
            >
              <span className="text-sm text-text">
                {item.label}
                {item.required && <span className="ml-1 text-danger">*</span>}
              </span>
            </Checkbox>
          </li>
        ))}
      </ul>
    </div>
  );
}
