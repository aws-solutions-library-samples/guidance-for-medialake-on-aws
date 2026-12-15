/**
 * AttemptPicker — choose which attempt of a step to look at.
 *
 * A step that was re-driven has one recorded attempt per redrive, each with its
 * own status, timing, documents and logs. The step views showed only the latest,
 * so "what went wrong the first time" had no answer once a retry succeeded.
 *
 * Renders nothing for a step with a single attempt — the common case — so it
 * costs a row only where there is a choice to make.
 */

import { Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { StepExecution } from '../types';

export interface AttemptPickerProps {
  /** Every recorded attempt of the step, oldest first (as the timeline returns them). */
  attempts: ReadonlyArray<Pick<StepExecution, 'attempt' | 'status'>> | undefined;
  /** The attempt on show (its redrive epoch). */
  value: number;
  onChange: (attempt: number) => void;
}

export function AttemptPicker({ attempts, value, onChange }: AttemptPickerProps) {
  const { t } = useI18n('workflows');
  if (!attempts || attempts.length < 2) return null;

  const items = attempts.map((attempt, index) => ({
    id: String(attempt.attempt),
    // Numbered by position: the redrive epoch is an internal counter that can
    // skip, and "Attempt 2 of 3" is what the reader is counting.
    label:
      t('PIPELINES.EXECUTIONS.DETAIL.RETRY_STATE', { current: index + 1, max: attempts.length }) +
      ` · ${t(`PIPELINES.EXECUTIONS.STATUS.${attempt.status.toUpperCase()}`)}` +
      (index === attempts.length - 1
        ? ` (${t('PIPELINES.EXECUTIONS.DETAIL.ATTEMPT_LATEST')})`
        : ''),
  }));

  return (
    <div className="w-full max-w-xs" data-testid="attempt-picker">
      <Select
        size="sm"
        aria-label={t('PIPELINES.EXECUTIONS.DETAIL.ATTEMPT_PICKER')}
        selectedKey={String(value)}
        onSelectionChange={(key) => {
          if (key !== null) onChange(Number(key));
        }}
        items={items}
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>
    </div>
  );
}
