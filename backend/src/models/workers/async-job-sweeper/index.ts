/**
 * Stale job sweeper — the backstop that makes "every job closes" true.
 *
 * A job only reaches a terminal state because something wrote one. Three things
 * can write one, and none of them covers every case:
 *
 * * the **worker**, when it finishes or fails — but not when it is killed;
 * * the **DLQ consumer**, when a message exhausts `maxReceiveCount` — but the
 *   embedding re-drive sends a FRESH message each pickup, so its receive count
 *   never accumulates and those jobs never reach the DLQ by that route at all;
 * * the **read routes**, which infer failure from `deadlineAt` — but that is
 *   inference at read time. It tells whoever asks, and nobody else. The stored
 *   status stays `processing` and no event is ever published, so a paused Step
 *   Functions execution is never resumed and waits out its own task timeout.
 *
 * This closes the gap for all of them: it finds non-terminal jobs past their
 * deadline, WRITES the terminal state, and publishes the terminal events. After
 * this, read-time inference and stored state agree, and anything waiting is told.
 *
 * ## Why a sparse-index Query
 *
 * Unfinished jobs carry `SWEEP_PK = NONTERMINAL#{shard}` and
 * `SWEEP_SK = {deadlineAt}#{jobId}`; the keys are removed in the same write that
 * records a terminal status. Each run Queries every shard for `SWEEP_SK < now`,
 * oldest first, so it reads only jobs that are already due — never the healthy
 * ones — and a backlog drains oldest-first across runs. The previous bounded Scan
 * of a status GSI returned rows in hash order and filtered due ones afterwards, so
 * enough not-yet-due jobs could keep a stale one out of every run's budget.
 *
 * Jobs with no deadline are not in the index and are never swept (their TTL
 * collects them); see `sweepKeys` in the repository.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { Tracer } from '@aws-lambda-powertools/tracer';
import { Metrics, MetricUnit } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from '../../infra/metrics.js';
import middy from '@middy/core';
import { backgroundMiddleware } from '@medialake/utilities';
import { announceJobFailure, type JobIdentity } from '../../application/job-lifecycle.js';
import {
    JobTransitionError,
    markFailed,
    queryDueJobs,
    type SweepCandidate,
} from '../../infra/invocation-repository.js';

const logger = new Logger({ serviceName: 'models-async-job-sweeper' });
const tracer = new Tracer({ serviceName: 'models-async-job-sweeper' });
const metrics = new Metrics({
    namespace: MODELS_METRICS_NAMESPACE,
    serviceName: 'models-async-job-sweeper',
});

/**
 * Most jobs to close in one run.
 *
 * Bounded so a pathological backlog cannot run the sweep past its own timeout and
 * accomplish nothing; the next scheduled run continues. Under normal conditions
 * this list is empty.
 */
const MAX_PER_RUN = 200;

const FAILURE = {
    code: 'JOB_TIMEOUT',
    message:
        'The job exceeded its deadline without completing. Its worker was lost; ' +
        'resubmit the request.',
} as const;

/** Is this job past the point where it could still legitimately be running? */
export function isPastDeadline(job: Pick<SweepCandidate, 'deadlineAt'>, now: number): boolean {
    return Date.parse(job.deadlineAt) < now;
}

/**
 * Does a worker hold this job right now?
 *
 * The lease is taken for the worker invocation's remaining budget, so an unexpired
 * one proves a worker is alive even when the submission deadline has passed — a
 * one-shot job picked up late and running near the 15-minute limit is exactly
 * that case. Failing it releases the lease mid-call; the provider still bills, and
 * the worker's success write then finds a terminal job and discards the answer.
 */
export function hasLiveLease(job: Pick<SweepCandidate, 'leaseUntil'>, now: number): boolean {
    if (!job.leaseUntil) return false;
    const until = Date.parse(job.leaseUntil);
    return !Number.isNaN(until) && until > now;
}

const lambdaHandler = async (): Promise<void> => {
    const now = Date.now();
    const { jobs: candidates, leasedSkipped } = await queryDueJobs(new Date(now).toISOString(), {
        limit: MAX_PER_RUN,
    });
    // The Query already bounds by deadline and lease; re-checked here so the
    // decision to close a job never rests on index semantics alone.
    const pastDeadline = candidates.filter((job) => isPastDeadline(job, now));
    const stale = pastDeadline.filter((job) => !hasLiveLease(job, now));

    logger.info('Swept for stale jobs', {
        due: candidates.length,
        stale: stale.length,
        // Past deadline but still leased: left for the worker to finish.
        leased: leasedSkipped + (pastDeadline.length - stale.length),
    });
    metrics.addMetric('StaleJobsFound', MetricUnit.Count, stale.length);

    for (const job of stale) {
        try {
            // The query is a snapshot; a worker can take the lease after it. The
            // condition re-checks the lease in the same write that closes the job.
            await markFailed(job.tenantId, job.jobId, FAILURE, { onlyIfLeaseExpired: true });
        } catch (error) {
            if (error instanceof JobTransitionError) {
                // Finished, vanished or leased between the query and the write. Either
                // way it is no longer this sweep's problem, and overwriting a recorded
                // outcome or a live worker would be worse than skipping.
                continue;
            }
            // One bad row must not abandon the rest of the batch.
            logger.error('Failed to close stale job', {
                jobId: job.jobId,
                error: String(error),
            });
            continue;
        }

        const identity: JobIdentity = {
            tenantId: job.tenantId,
            jobId: job.jobId,
            invocationType: job.invocationType,
            logicalModelId: job.logicalModelId,
            provider: job.provider,
            providerModelId: job.providerModelId,
            // Not stored on the job record; the terminal events only use it for the
            // billing fact's region dimension, and an empty value is honest about
            // not knowing rather than inventing one.
            region: '',
            aliasId: job.aliasId ?? null,
            routeIndex: job.routeIndex ?? null,
        };

        // The whole point: whatever was waiting on this job is told, rather than
        // discovering it via its own timeout.
        await announceJobFailure(identity, {
            httpStatus: 504,
            code: FAILURE.code,
            message: FAILURE.message,
            retryable: true,
            recognised: true,
        });

        logger.warn('Closed a stale job', {
            jobId: job.jobId,
            tenantId: job.tenantId,
            invocationType: job.invocationType,
            deadlineAt: job.deadlineAt,
        });
        metrics.addMetric('StaleJobsClosed', MetricUnit.Count, 1);
    }
};

export const handler = middy(lambdaHandler).use(
    backgroundMiddleware({ logger, tracer, metrics }),
);
