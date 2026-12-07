/**
 * A status pill that shows the **literal state name the API returned**.
 *
 * Not a friendly relabelling. The five-tier colour is the fast read and the text is
 * the precise one, so mapping `partial_failed` to "Partly done" would trade the
 * precise half for nothing — and a state the client does not recognise still has to
 * render as itself rather than as "unknown", because the vocabulary can grow ahead of
 * the frontend.
 *
 * Job-level pills are mono (the state is an identifier at that level); per-resource
 * pills are not, because a row's status reads as a word in a table.
 */
import { tierForJobState, tierForResourceStatus, tierStyle } from '../config/statusTiers';

export interface JobStatusPillProps {
  /** For `level="job"` a job state; for `level="resource"` a projected status. */
  state: string;
  level: 'job' | 'resource';
  /** Only meaningful at resource level — the rollback axis wins when set. */
  rollbackStatus?: string;
  /**
   * Only meaningful at resource level. The update axis, which wins over creation.
   *
   * Required for an update job's rows to tint at all: without it the tier resolves
   * from `create_status`, which on an updated resource is still `pending` — so the one
   * row class the update surface exists to report renders grey, identical to a row
   * that has not started.
   */
  updateStatus?: string;
}

export function JobStatusPill({ state, level, rollbackStatus, updateStatus }: JobStatusPillProps) {
  const tier =
    level === 'job'
      ? tierForJobState(state)
      : tierForResourceStatus(state, rollbackStatus ?? 'none', updateStatus ?? '');

  return (
    <span
      // The literal value is the accessible name too: a screen reader hears the same
      // precise state a sighted user reads, not a colour.
      data-tier={tier}
      className={[
        'inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium',
        level === 'job' ? 'font-mono' : '',
      ]
        .filter(Boolean)
        .join(' ')}
      style={tierStyle(tier, 'pill')}
    >
      {state}
    </span>
  );
}
