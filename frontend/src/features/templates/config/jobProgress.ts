/**
 * How far along a job is — read from the axis that job's kind actually writes.
 *
 * An import reports `created / total`. An **update creates almost nothing**: its rows
 * land as `updated`, `unchanged`, `skipped_kept_mine` or `orphaned`, and only an `add`
 * disposition ever increments `created`. Reading `created` on an update of eight
 * resources reports "0 of 8" from start to finish — the progress line, the failure count
 * and the screen-reader rollup all agreeing on a number that is never right.
 *
 * So the numerator is chosen by kind, in one place, and every surface that shows
 * progress reads it from here rather than reaching for `counts.created` directly.
 */
import type { ImportJob, JobCounts, JobKind } from '../types';

export interface JobProgress {
  /** Rows that reached a settled outcome, whatever that outcome was. */
  done: number;
  total: number;
  /** Rows that failed outright. Never includes a conflict, which is a pending decision. */
  failed: number;
  /**
   * Rows waiting on a person rather than on the platform. Always `0` for an import,
   * whose parking is job-level (`awaiting_bindings`) rather than per-resource.
   */
  awaitingDecision: number;
}

/**
 * The update axis' settled outcomes.
 *
 * `unchanged` and `orphaned` count as done because they are *finished*: nothing further
 * will happen to those resources. Excluding them would leave an update that correctly
 * did nothing reporting as permanently incomplete — which is exactly what a reader would
 * read as a hang.
 */
function updateDone(counts: JobCounts): number {
  return (
    counts.updated +
    counts.added +
    counts.unchanged +
    counts.skippedKeptMine +
    counts.orphaned +
    // Shared installations: adopted from another entry, or released and removed.
    (counts.adopted ?? 0) +
    (counts.removed ?? 0)
  );
}

export function jobProgress(counts: JobCounts, kind?: JobKind): JobProgress {
  if (kind === 'update' || kind === 'uninstall') {
    return {
      done: updateDone(counts),
      total: counts.total,
      failed: counts.failed,
      // A conflict is not a failure and not progress: it is the plan asking a question.
      awaitingDecision: counts.conflict,
    };
  }
  return {
    // Deliberately `created` alone, matching what the import surface has always
    // reported and what `job.progress` is worded as. Adoption is reported separately
    // (`job.reusedExisting`) because "created" and "already there" are different facts.
    done: counts.created,
    total: counts.total,
    failed: counts.failed,
    awaitingDecision: 0,
  };
}

/** Convenience for the common case of holding a whole job. */
export function progressFor(job: Pick<ImportJob, 'counts' | 'kind'>): JobProgress {
  return jobProgress(job.counts, job.kind);
}
