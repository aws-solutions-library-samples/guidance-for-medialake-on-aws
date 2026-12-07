/**
 * What a job's status MEANS to a reader.
 *
 * A stored status can be stale. A worker that runs out of memory or is killed
 * writes nothing, so the record keeps saying `processing` for the remainder of its
 * 90-day TTL, and anything waiting on the job waits for a worker that no longer
 * exists.
 *
 * The previous rule reported such a job as `queued`, on the theory that it was
 * eligible for re-processing. That was misleading in the way that matters: nothing
 * re-queues it, so `queued` promised progress that was never going to happen, and a
 * pipeline had no signal to act on until its own task timeout fired. Past its
 * deadline a job is reported as `failed` with a named reason, which is both true
 * and actionable.
 *
 * A live worker lease overrides the deadline. A worker holding the lease is alive
 * by definition (it lapses by the clock if the worker dies), so a job past its
 * deadline while leased is still running, not lost. This is the same rule the
 * sweeper applies before closing a job (`hasLiveLease`), so a read never reports
 * failed a job the sweeper would leave alone.
 *
 * Pure and shared, so the single-job read and the list read cannot disagree —
 * previously each carried its own copy of the rule.
 *
 */

import type { JobStatus } from './models.js';

/** The fields of a job record this rule needs. */
export interface JobStatusFacts {
    status: JobStatus;
    deadlineAt: string;
    processingDeadline?: string | null;
    /** The worker lease expiry; in the future while a worker holds the job. */
    leaseUntil?: string | null;
}

export interface EffectiveStatus {
    status: JobStatus;
    /** Present when the status was derived rather than stored. */
    error?: { code: string; message: string };
}

/**
 * Resolve the status a caller should be told about.
 *
 * `now` is injectable so a test can pin it instead of sleeping.
 */
export function effectiveJobStatus(job: JobStatusFacts, now = Date.now()): EffectiveStatus {
    if (job.status !== 'processing' && job.status !== 'queued') {
        return { status: job.status };
    }

    // A live lease proves a worker is alive, even past the deadline.
    if (job.leaseUntil) {
        const until = Date.parse(job.leaseUntil);
        if (!Number.isNaN(until) && until > now) return { status: job.status };
    }

    // The job-level deadline: the outer bound on the whole job, set at submission
    // and moved out when a worker picks the job up.
    if (Date.parse(job.deadlineAt) < now) {
        return {
            status: 'failed',
            error: {
                code: 'JOB_TIMEOUT',
                message:
                    'The job exceeded its deadline without completing. Its worker was lost; ' +
                    'resubmit the request.',
            },
        };
    }

    return { status: job.status };
}
