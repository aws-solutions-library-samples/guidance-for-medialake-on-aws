/**
 * The `Job` pick of one saved field row on the block screen: what the field is for on a
 * screen (the row title, the confidence chip, the paragraph).
 *
 * It follows the display pick beside it: a saved row only, saved at once with the block's ETag,
 * disabled for a reader and while a save is in flight. It lists only the jobs the server would
 * accept for this block's scope and plane and this field's catalog type, so a refusal is the
 * rare case. Picking a job another row holds moves it (the caller clears the other row in the
 * same save). Keyboard and screen reader use is the select's own: Enter or Space opens it, the
 * arrow keys move, and the one-line description of the picked job is announced with the pick.
 */

import { useI18n } from '@/i18n';
import { Select, SelectItem } from '@/shared/components/ui/primitives';
import { jobsFor, type FieldJob } from '../domain';

interface JobPickProps {
  /** The field's saved name. */
  name: string;
  /** The field's catalog type, when it is read. */
  type: string | undefined;
  scope: string;
  plane: string;
  /** The job the field holds now. */
  job: FieldJob | null;
  /** A save is in flight: the pick is drawn and does nothing. */
  isDisabled: boolean;
  /** The person may change the block's display settings; a reader sees the job as text. */
  canChange: boolean;
  /** The field is `hidden`: a job on it is still drawn by that job, and the row says so. */
  hidden: boolean;
  onChange: (job: FieldJob | null) => void;
}

export function JobPick({
  name,
  type,
  scope,
  plane,
  job,
  isDisabled,
  canChange,
  hidden,
  onChange,
}: JobPickProps) {
  const { t } = useI18n(['schema']);
  const legal = jobsFor(scope, plane, type);
  // A job the field holds stays listed even when it is no longer legal, so the pick never
  // shows an empty value for a saved job; the server's publish check says what is wrong.
  const offered = job && !legal.includes(job) ? [job, ...legal] : legal;
  // A reader sees the job the field holds, as text, and no control.
  if (!canChange) {
    if (!job) return null;
    return (
      <p className="text-[11px] text-text-secondary" data-testid={`job-readonly-${name}`}>
        {t('DISPLAY.JOB_READONLY', { job: t(`DISPLAY.JOBS.${job.toUpperCase()}`) })}
      </p>
    );
  }
  // A block with no job legal for this field has nothing to pick.
  if (offered.length === 0) return null;
  const items = offered.map((id) => ({ id, label: t(`DISPLAY.JOBS.${id.toUpperCase()}`) }));
  const describedBy = job ? `job-description-${name}` : undefined;
  return (
    <div className="space-y-1" data-testid={`job-pick-${name}`}>
      <Select
        size="sm"
        aria-label={t('DISPLAY.JOB_FOR', { field: name })}
        aria-describedby={describedBy}
        data-testid={`job-select-${name}`}
        items={items}
        selectedKey={job}
        isDisabled={isDisabled}
        placeholder={t('DISPLAY.JOB_NONE')}
        clearAction={{ label: t('DISPLAY.JOB_CLEAR', { field: name }) }}
        onSelectionChange={(key) => onChange(key === null ? null : (String(key) as FieldJob))}
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>
      {job && (
        <p id={describedBy} className="text-[11px] text-text-secondary">
          {t(`DISPLAY.JOB_DESCRIPTIONS.${job.toUpperCase()}`)}
        </p>
      )}
      {job && hidden && (
        <p className="text-[11px] text-text-secondary" data-testid={`job-hidden-note-${name}`}>
          {t('DISPLAY.JOB_HIDDEN_NOTE')}
        </p>
      )}
    </div>
  );
}
