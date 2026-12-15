/**
 * A job sent while its model's Deployment is still being set up waits instead of failing.
 *
 * A self-hosted endpoint that scales from zero accepts the request and answers after its
 * cold start. A Deployment that is still `provisioning` (or waiting for its artifacts) has
 * no endpoint to accept it yet, and the route chooser said `MODEL_UNAVAILABLE` at once. That
 * state clears by itself, so the job is parked and re-driven with a growing delay until the
 * Deployment is ready, bounded by `PROVISIONING_WAIT_MAX_MS` from the job's submission.
 *
 * Pure: the worker owns the parking (`run-job.ts`).
 */

import { ModelUnavailableError } from '../../domain/model-unavailable.js';

/**
 * Deployment statuses that end on their own when the install finishes. `waiting_for_capacity`
 * is deliberately absent: it ends only after a retry backoff of 15 minutes or more, so a
 * parked job fails with that status as soon as the Deployment flips to it. The driver flips
 * a create that has launched no instance after its launch deadline (default 15 min) instead
 * of after SageMaker's own hour, which is what ends a job's wait early.
 */
const SELF_CLEARING_STATUSES: ReadonlySet<string> = new Set([
    'provisioning',
    'queued',
    'waiting_for_artifacts',
    'updating',
]);

/**
 * How long after submission a job keeps waiting. The longest endpoint provisioning the
 * platform allows is 60 minutes (`provision_timeout_seconds`); the rest covers the artifact
 * wait that precedes it. A Deployment that fails inside this window fails the job on the
 * next attempt, with its own status.
 */
export const PROVISIONING_WAIT_MAX_MS = 90 * 60 * 1000;

/** Seconds before the next attempt, by attempt number: 15 s doubling to a 5 minute ceiling. */
export function provisioningBackoffSeconds(attempt: number): number {
    const n = Math.max(0, Math.trunc(attempt));
    return Math.min(300, 15 * 2 ** Math.min(n, 5));
}

/**
 * Seconds to park the job for, or null when the failure is final (not a Deployment that is
 * on its way up, or the wait has run out).
 */
export function provisioningWaitSeconds(
    error: unknown,
    job: { queuedAt?: string | null; pollAttempts?: number },
    nowMs = Date.now(),
): number | null {
    if (!(error instanceof ModelUnavailableError) || !error.retryable) return null;
    if (!SELF_CLEARING_STATUSES.has(error.details.blockingStatus)) return null;
    const queued = job.queuedAt ? Date.parse(job.queuedAt) : Number.NaN;
    // Without a submission time the bound cannot be checked: fail rather than wait unbounded.
    if (Number.isNaN(queued) || nowMs - queued >= PROVISIONING_WAIT_MAX_MS) return null;
    return provisioningBackoffSeconds(job.pollAttempts ?? 0);
}
