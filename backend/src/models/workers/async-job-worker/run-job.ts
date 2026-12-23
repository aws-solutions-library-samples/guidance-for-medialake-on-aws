/**
 * One job, start to finish.
 *
 * Owns everything that must happen for EVERY job regardless of type: the
 * at-least-once guard, the status transitions, the timing, and the terminal event
 * fan-out. Processors only run the work and return a result.
 *
 * That split is the fix for a specific class of bug. Previously the worker was an
 * if/else chain in which each branch wrote its own status, rebuilt its own `timing`
 * map and published its own events — so adding a job type meant remembering all
 * three, and one branch's hand-built `timing` map is what has been wiping
 * `queuedAt` off every job in the table. Here a new type is a registry entry and
 * cannot forget anything.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { toErrorOutcome } from '../../application/error-outcome.js';
import { heartbeatDeadlineMs, pickupDeadlineAt } from '../../domain/job-deadlines.js';
import {
    announceJobFailure,
    announceJobSuccess,
    type JobIdentity,
} from '../../application/job-lifecycle.js';
import {
    getJob,
    invocationRecordExists,
    JobTransitionError,
    markFailed,
    markProcessing,
    markSucceeded,
    writeInvocationRecord,
    type JobRecord,
} from '../../infra/invocation-repository.js';
import { loadPayload } from '../../infra/job-payload-store.js';
import type { HydratedJobPayload, JobPayload } from '../../infra/sqs-client.js';
import { requeueJob } from '../../infra/sqs-client.js';
import { currentPollGeneration, redriveJob } from '../../application/job-redrive.js';
import { PROCESSORS } from './processors/index.js';
import { recordDeploymentOutcome } from './deployment-outcome.js';
import { provisioningWaitSeconds } from './provisioning-wait.js';
import { workerMetrics } from './worker-metrics.js';
import { MetricUnit } from '@aws-lambda-powertools/metrics';
import { JobBudgetExceededError } from '../../application/errors.js';

const logger = new Logger({ serviceName: 'async-job-worker' });

/**
 * Time kept back from the Lambda budget when a processor's provider call is aborted:
 * enough to write the failure, announce it and return before Lambda kills the worker.
 */
const WORKER_BUDGET_HEADROOM_MS = 60_000;

/** Slack added past the holder's lease so the deferred copy arrives after it expires. */
const LEASE_DEFERRAL_SLACK_SECONDS = 5;
/** Used when the refusal did not carry the holder's lease expiry. */
const LEASE_DEFERRAL_FALLBACK_SECONDS = 60;
/** SQS's DelaySeconds ceiling. */
const MAX_SQS_DELAY_SECONDS = 900;

/**
 * Delay for re-sending a current message refused as `leased`: until the holder's
 * lease runs out plus slack, clamped to SQS's 1..900 s. A lease longer than 900 s
 * just takes another deferral round; each round re-checks the record.
 */
export function leaseDeferralSeconds(leaseUntil: string | undefined, nowMs = Date.now()): number {
    const untilMs = leaseUntil ? Date.parse(leaseUntil) : Number.NaN;
    const raw = Number.isFinite(untilMs)
        ? Math.ceil((untilMs - nowMs) / 1000) + LEASE_DEFERRAL_SLACK_SECONDS
        : LEASE_DEFERRAL_FALLBACK_SECONDS;
    return Math.min(MAX_SQS_DELAY_SECONDS, Math.max(1, raw));
}

/**
 * Raised when re-queueing a still-pending job fails.
 *
 * NOT a job failure: the provider invocations are running, their handles are
 * persisted, and the only thing that went wrong is the message that would have
 * woken us again. Rethrown so the SQS event source redelivers, and the next pickup
 * resumes from the persisted handles.
 */
export class JobRequeueFailedError extends Error {
    constructor(
        jobId: string,
        readonly cause: unknown,
    ) {
        super(`Failed to re-queue job '${jobId}' for continued polling`);
        this.name = 'JobRequeueFailedError';
    }
}

/**
 * A job whose model call SUCCEEDED but whose result could not be persisted.
 *
 * Distinct because the correct handling is the opposite of a failure. The provider
 * ran, answered, and billed; only our write of that answer failed. Reporting it as a
 * failed invocation would tell the caller something untrue about work they paid for,
 * and would resume a paused pipeline down its error branch for a call that actually
 * worked. Raised so the message is redelivered instead.
 */
export class JobResultPersistFailedError extends Error {
    constructor(readonly jobId: string, readonly cause: unknown) {
        super(`Job '${jobId}' succeeded but its result could not be persisted`);
        this.name = 'JobResultPersistFailedError';
    }
}

/**
 * How many times to attempt a terminal write before giving up.
 *
 * Retried at all because the alternative is losing an answer that has already been
 * paid for: by the time this runs the provider call is complete and billed, so a
 * transient DynamoDB blip must not be allowed to discard it.
 */
const TERMINAL_WRITE_ATTEMPTS = 3;

/** Retry a terminal write over transient faults, but never over a refused transition. */
async function writeTerminalWithRetry<T>(
    op: () => Promise<T>,
    onGiveUp: (error: unknown) => never,
): Promise<T> {
    let lastError: unknown;
    for (let attempt = 1; attempt <= TERMINAL_WRITE_ATTEMPTS; attempt++) {
        try {
            return await op();
        } catch (error) {
            // A refused transition is a decision, not a fault; retrying cannot change
            // it and the caller needs to see it immediately.
            if (error instanceof JobTransitionError) throw error;
            lastError = error;
            if (attempt < TERMINAL_WRITE_ATTEMPTS) {
                await new Promise((resolve) => setTimeout(resolve, 250 * 2 ** (attempt - 1)));
            }
        }
    }
    return onGiveUp(lastError);
}

/** Run one job to a terminal state, or leave it running and re-queue it. */
export async function runJob(
    payload: JobPayload,
    remainingMs: number,
): Promise<void> {
    const { tenantId, jobId } = payload;

    // The message is a POINTER — SQS caps a message at 256 KB, so the request
    // lives on the record. The fallback covers messages already in flight when
    // this deployed and can go once none remain.
    let hydrated: HydratedJobPayload;
    const stored = await getJob(tenantId, jobId);

    if (!stored) {
        // No record: nothing to run, no status to move, nobody to answer. Dropping
        // is right — failing the batch would redeliver forever on a job whose row
        // has expired or was never written.
        logger.error('Job record not found; dropping message', { jobId, tenantId });
        return;
    }

    // The at-least-once guard.
    //
    // SQS may deliver a message more than once, and the visibility timeout is
    // deliberately longer than the Lambda budget, so a redelivery after completion
    // is expected rather than exceptional. Re-running the job would invoke the
    // provider a second time and bill for it — for a fifteen-minute model that is
    // a real amount of money for zero new information.
    if (stored.status === 'succeeded' || stored.status === 'failed') {
        logger.info('Job already terminal; skipping redelivered message', {
            jobId,
            status: stored.status,
        });
        return;
    }

    // An oversized request lives in S3, not on the record: `storePayload` wrote a
    // `requestRef` and left `requestPayload` an EMPTY OBJECT — which is not
    // `undefined`, so neither branch below would have noticed and the processor
    // would reject a job whose request exists. Resolved here rather than in a
    // processor so every invocation type gets it by construction, the same reason
    // `storePayload` sits in `createJob` instead of in each writer.
    const inlineRequest =
        payload.requestPayload !== undefined ? payload.requestPayload : stored.requestPayload;
    const requestFromRef =
        stored.requestRef && Object.keys(inlineRequest ?? {}).length === 0
            ? await loadPayload(stored.requestRef)
            : undefined;
    hydrated = { ...payload, requestPayload: requestFromRef ?? inlineRequest };

    const identity: JobIdentity = {
        tenantId,
        jobId,
        invocationType: payload.invocationType,
        logicalModelId: payload.logicalModelId,
        provider: payload.provider,
        providerModelId: payload.providerModelId,
        region: payload.region,
        aliasId: payload.aliasId ?? null,
        routeIndex: payload.routeIndex ?? null,
    };

    const processor = PROCESSORS[payload.invocationType];
    if (!processor) {
        // A job type nothing can run is a permanent failure, not a retry: the
        // caller must be told rather than left polling `queued`.
        const outcome = toErrorOutcome(
            Object.assign(new Error(`No processor for '${payload.invocationType}'`), {
                name: 'UnsupportedJobTypeError',
            }),
        );
        await markFailed(tenantId, jobId, {
            code: 'UNSUPPORTED_JOB_TYPE',
            message: `No processor is registered for invocation type '${payload.invocationType}'`,
        }).catch(() => undefined);
        await announceJobFailure(identity, {
            ...outcome,
            code: 'UNSUPPORTED_JOB_TYPE',
        });
        return;
    }

    let leased: JobRecord | null = null;
    try {
        leased = await markProcessing(tenantId, jobId, {
            // The superseded-message check rides on the lease write: a message whose
            // generation is below the record's is refused in the same condition, so
            // dropping a stale backstop costs no extra read. Absent on an initial
            // enqueue, which is always accepted.
            payloadGeneration: payload.pollGeneration,
            startedAt: new Date().toISOString(),
            processingDeadline: new Date(Date.now() + remainingMs).toISOString(),
            // The run bound counts from now, not from submission: time spent queued
            // is not a lost worker. Never earlier than the stored deadline.
            deadlineAt: pickupDeadlineAt(stored.deadlineAt, payload.invocationType, payload.provider),
            // The worker lease. A parked job can be re-driven by two messages at
            // once — its delayed backstop poll and a provider-callback wake — and
            // the visibility timeout only guards one message. Whoever takes the
            // lease runs the step; the other delivery is dropped below. Held for
            // this invocation's remaining budget, so a worker that dies releases it
            // by the clock before SQS redelivers its own message.
            lease: { acquireUntil: new Date(Date.now() + remainingMs).toISOString() },
        });
    } catch (error) {
        if (error instanceof JobTransitionError && error.reason === 'already_terminal') {
            // Lost a race with another delivery of the same message. The other one
            // finished the work; this one must not repeat it.
            logger.info('Job reached a terminal state before this delivery started', { jobId });
            return;
        }
        if (error instanceof JobTransitionError && error.reason === 'leased') {
            if (payload.pollGeneration !== undefined) {
                // A message with a generation that was refused as `leased` (not
                // `superseded`, which `transitionJob` classifies first) is CURRENT,
                // and may be the only current message. Dropping it can strand the
                // job: once its generation is on the record, the holder's own
                // older message is refused as superseded on redelivery, so if the
                // holder dies (timeout, crash, a failed requeue) nothing valid is
                // left and the sweeper later fails a healthy, paid provider job.
                //
                // So defer it, same payload and same generation, no bump, until the
                // lease runs out. It converges: a holder that parks sends a higher
                // generation (this copy is later superseded); a holder that
                // finishes makes it `already_terminal`; a holder that dies lets it
                // run once the lease expires. A failed send propagates so SQS
                // redelivers this message, which stays current.
                const delaySeconds = leaseDeferralSeconds(error.leaseUntil);
                await requeueJob(payload, delaySeconds);
                logger.info('Job is leased by another worker; deferring this current message', {
                    jobId,
                    payloadGeneration: payload.pollGeneration,
                    delaySeconds,
                });
                workerMetrics.addMetric('LeasedMessagesDeferred', MetricUnit.Count, 1);
                return;
            }
            // No generation: an initial enqueue. Dropping is safe because such a
            // message is always accepted on redelivery (the generation check never
            // refuses it), so the holder's own message can never be stranded by
            // dropping this one; running alongside the holder would fetch and store
            // the same provider result twice.
            logger.info('Job is being run by another worker; dropping this delivery', {
                jobId,
            });
            return;
        }
        if (error instanceof JobTransitionError && error.reason === 'superseded') {
            // A newer re-drive message exists (a callback wake overtook this delayed
            // backstop, or a later park). It will run the next step; this one must
            // not call the provider, fail the job or announce anything.
            logger.info('Dropping a superseded re-drive message', {
                jobId,
                payloadGeneration: payload.pollGeneration,
            });
            workerMetrics.addMetric('SupersededMessagesDropped', MetricUnit.Count, 1);
            return;
        }
        throw error;
    }

    // The provider-already-ran guard.
    //
    // `executeInvocation` writes the invocation record BEFORE the job's terminal
    // state, so a `processing` job that already has one is a job whose model call
    // completed and was billed — we simply failed to write the result. Re-running it
    // would invoke and pay for the same work twice, which is exactly what the
    // redelivery of a `JobResultPersistFailedError` would otherwise cause.
    //
    // The result itself is gone (it lived only in the failed write), so this closes
    // the job with a named reason rather than pretending to recover it. The caller
    // learns the truth — the call happened, the answer was lost, resubmit — and is
    // charged once instead of twice.
    //
    // A Bedrock-hosted Pegasus analysis is one-shot exactly like `chat` (there is no
    // provider task to poll back), so it takes the same guard; a TwelveLabs analysis
    // does not need it, because a redelivery re-reads the finished task for free.
    //
    // Checked AFTER the lease is taken, not before: two deliveries checking before
    // either holds the lease could both see "no record" and both call the provider.
    // Bounded to records written since the job was queued, which is the earliest the
    // call could have run.
    //
    // Only a job a previous attempt already started can have a record. `startedAt`
    // is written by the same `markProcessing` that takes the lease, before the
    // provider is called, so a record read with no `startedAt` and still `queued`
    // proves no attempt reached the provider. Skipping the lookup there keeps the
    // first delivery of every job, the common case, off a query that pages a
    // tenant's recent invocations.
    const oneShotProviderCall =
        payload.invocationType === 'chat' ||
        (payload.invocationType === 'video_analysis' && payload.provider === 'bedrock');
    const previousAttempt = Boolean(stored.timing?.startedAt) || stored.status !== 'queued';
    let alreadyInvoked = false;
    if (oneShotProviderCall && previousAttempt) {
        try {
            alreadyInvoked = await invocationRecordExists(tenantId, jobId, {
                since: stored.timing?.queuedAt,
                // A throttled attempt parks the job and leaves an `error` record; only a
                // call that answered means the work was done and paid for.
                successOnly: true,
            });
        } catch (error) {
            // Unknown is not "no record": invoking now could bill twice. Give the
            // lease back so the redelivery is not dropped as `leased` for the rest of
            // this budget. Safe because the provider has not been called by this
            // attempt; a release that fails only delays the retry until the lease
            // expires by the clock.
            await markProcessing(tenantId, jobId, { lease: 'release' }).catch((releaseError) =>
                logger.warn('Could not release the lease after a failed invocation lookup', {
                    jobId,
                    error: String(releaseError),
                }),
            );
            throw error;
        }
    }
    if (alreadyInvoked) {
        logger.error('Job already invoked the provider; closing without re-running', {
            jobId,
        });
        const outcome = {
            httpStatus: 500,
            code: 'RESULT_PERSIST_FAILED',
            message:
                'The model call completed but its result could not be stored. You have ' +
                'been charged once for it; resubmit to obtain the answer.',
            retryable: true,
            recognised: true,
        } as const;
        try {
            await markFailed(tenantId, jobId, {
                code: outcome.code,
                message: outcome.message,
            });
        } catch (error) {
            if (!(error instanceof JobTransitionError)) throw error;
            return;
        }
        await announceJobFailure(
            {
                tenantId,
                jobId,
                invocationType: payload.invocationType,
                logicalModelId: payload.logicalModelId,
                provider: payload.provider,
                providerModelId: payload.providerModelId,
                region: payload.region,
                aliasId: payload.aliasId ?? null,
                routeIndex: payload.routeIndex ?? null,
            },
            outcome,
        );
        return;
    }

    // The worker's own budget, with headroom to write the outcome. A processor waiting
    // on one synchronous provider call honours it, so a call that would outlive this
    // invocation fails the job by name instead of Lambda killing the worker mid-call and
    // leaving the job `processing` for the sweeper (see ProcessorContext.abortSignal).
    const budget = new AbortController();
    const budgetTimer = setTimeout(
        () => budget.abort(),
        Math.max(0, remainingMs - WORKER_BUDGET_HEADROOM_MS),
    );
    try {
        const result = await processor.run(hydrated, {
            remainingMs,
            providerInvocations: stored.providerInvocations ?? [],
            pollAttempts: stored.pollAttempts ?? 0,
            queuedAt: stored.timing?.queuedAt ?? null,
            abortSignal: budget.signal,
        }).finally(() => clearTimeout(budgetTimer));

        // ── Still running ─────────────────────────────────────────────
        //
        // Only async embedding produces this. Bedrock publishes no EventBridge
        // event for `StartAsyncInvoke` and a video embed routinely outlives the
        // worker's budget, so the job stays `processing` and re-drives itself. An
        // explicit delayed send rather than throwing: throwing counts against
        // maxReceiveCount and would land a healthy long job on the DLQ.
        if (result.outcome === 'pending') {
            const parked = await markProcessing(tenantId, jobId, {
                providerInvocations: result.providerInvocations,
                // The heartbeat. This pickup proves the worker is alive, so the
                // sweeper deadline moves out to cover the next cycle. Without it the
                // submission-time deadline (derived as if pickups were a minute
                // apart) closed a healthy hour-long Marengo embed as "worker lost"
                // at 105 minutes while its poll loop was three pickups in.
                deadlineAt: new Date(
                    Date.now() + heartbeatDeadlineMs(result.requeueDelaySeconds),
                ).toISOString(),
                // Count this pickup. Nothing was writing this, so `stored.pollAttempts`
                // stayed undefined for the life of every job — and two things silently
                // depended on it:
                //
                // 1. A processor's poll bound (`MAX_POLL_ATTEMPTS`,
                //    `AUDIO_MAX_POLL_ATTEMPTS`) is compared against it, so the bound
                //    could never be reached. A stuck job re-queued itself until the
                //    sweeper's wall-clock deadline caught it instead — later, and
                //    reported as a different thing.
                // 2. The audio processor derives `computeSeconds` from it, so a
                //    six-minute separation reported `computeSeconds: 0`. For a model
                //    that is unpriced by design that number is the ONLY cost signal
                //    there is, and zero is not an approximation of six minutes.
                //
                // Incremented here rather than in each processor so there is one
                // source: this is the function that knows a delivery happened and
                // owns the record it happened on.
                pollAttempts: (stored.pollAttempts ?? 0) + 1,
                // Parked: the next pickup (backstop or wake) may take the job.
                lease: 'release',
            });
            try {
                // The freshest generation we know: the park write returns the record
                // as it now is, which includes any bump a concurrent wake landed.
                const generation = currentPollGeneration(parked ?? leased ?? stored, payload);
                await redriveJob(payload, generation, result.requeueDelaySeconds);
            } catch (requeueError) {
                logger.error('Failed to re-queue job; leaving it for redelivery', {
                    jobId,
                    error: String(requeueError),
                });
                throw new JobRequeueFailedError(jobId, requeueError);
            }
            return;
        }

        // ── Finished ──────────────────────────────────────────────────
        //
        // Retried, and on exhaustion raised as its own error rather than falling
        // into the failure path below. The provider has already run and billed by
        // this point: treating a failed WRITE as a failed INVOCATION would report
        // work the caller paid for as having failed, and would resume a paused
        // pipeline down its error branch for a call that actually succeeded.
        await writeTerminalWithRetry(
            () =>
                markSucceeded(tenantId, jobId, {
                    result: result.result,
                    mediaOutputs: result.mediaOutputs ?? null,
                    cost: result.cost ?? null,
                    // Persisted as well as announced: for an unpriced model the
                    // quantities are the only observable record of what the job
                    // consumed, and the event stream is not reachable from the
                    // job read API.
                    usage: result.usage ?? null,
                    providerInvocations: result.providerInvocations,
                }),
            (error) => {
                throw new JobResultPersistFailedError(jobId, error);
            },
        );
        // The Deployment's error rate (a canary's abort threshold).
        await recordDeploymentOutcome(tenantId, jobId, 'succeeded');

        // The invocation LEDGER, not just the event.
        //
        // A generation job published ModelInvoked (so the cost aggregator saw it and
        // monthly spend was right) but never wrote an Invocation row, and the usage
        // views read that table. The effect: a \$0.21 video appeared in "Monthly
        // Spend" while "Spend by model" and "Recent invocations" — whose own caption
        // is "the individual calls behind the totals above" — omitted it entirely,
        // so the largest line of spend had no model attribution anywhere in the UI.
        //
        // Guarded by the same condition as `publishInvoked`: a job that ran the
        // invocation pipeline already recorded itself, and writing again would
        // double-count. `jobId` is reused as the invocation id, which is what
        // `invocationRecordExists` already assumes and makes the write idempotent
        // across a redelivered message.
        if (!result.invokedEventPublished) {
            try {
                await writeInvocationRecord({
                    tenantId,
                    invocationId: jobId,
                    logicalModelId: payload.logicalModelId,
                    aliasId: payload.aliasId ?? null,
                    routeIndex: payload.routeIndex ?? null,
                    provider: payload.provider,
                    providerModelId: payload.providerModelId,
                    region: payload.region,
                    invocationType: payload.invocationType,
                    mode: 'async',
                    // The caller recorded at SUBMISSION. A job's ledger row is written
                    // minutes after the request that asked for it, so without carrying
                    // this every asynchronous invocation reported as "Unattributed"
                    // however the submitter identified itself.
                    ...(payload.sourceService ? { sourceService: payload.sourceService } : {}),
                    ...(payload.callerContext ? { callerContext: payload.callerContext } : {}),
                    // The prompt a generation route compiled at submission, so
                    // a generated image is attributed to its prompt as an invoke is.
                    ...generationPromptAttribution(payload.requestPayload),
                    ...(result.droppedSettings?.length ? { droppedSettings: result.droppedSettings } : {}),
                    usage: result.usage ?? {},
                    cost: result.cost ?? { totalCost: null, currency: 'USD' },
                    latencyMs: result.latencyMs ?? 0,
                    retryCount: 0,
                    routesTried: [],
                    status: 'success',
                    errorCode: null,
                    executedAt: new Date().toISOString(),
                });
            } catch (ledgerError) {
                // Never fail a job that already produced billable output because its
                // ledger row could not be written — the aggregate is still correct
                // from the event. Logged loudly so the gap is visible.
                logger.error('Job succeeded but its invocation ledger row failed', {
                    jobId,
                    error: ledgerError instanceof Error ? ledgerError.message : String(ledgerError),
                });
            }
        }

        await announceJobSuccess(identity, {
            // A job that ran the invocation pipeline has already published its own
            // ModelInvoked, carrying the real usage and cost. Publishing again here
            // would double-count the spend.
            publishInvoked: !result.invokedEventPublished,
            usage: result.usage,
            cost: result.cost ?? undefined,
            latencyMs: result.latencyMs,
            // Same submission-time caller the ledger row above carries (E-3): the
            // Pipelines model-cost projection attributes by callerContext.executionId.
            caller: {
                ...(payload.sourceService ? { sourceService: payload.sourceService } : {}),
                ...(payload.callerContext ? { callerContext: payload.callerContext } : {}),
            },
        });

        logger.info('Job completed successfully', {
            jobId,
            invocationType: payload.invocationType,
        });
    } catch (error) {
        // A re-queue failure means the job is HEALTHY and merely needs this message
        // redelivered. Rethrow so the event source retries it; marking the job
        // failed here would discard provider work already running and already paid
        // for.
        if (error instanceof JobRequeueFailedError) {
            throw error;
        }

        // The invocation SUCCEEDED and only its result write failed. Rethrow so SQS
        // redelivers rather than recording a failure that would be untrue. The
        // redelivery is safe from double-billing: this job is still `processing`, and
        // the guard at the top of the next run sees the invocation record that
        // `executeInvocation` already wrote and closes the job without calling the
        // provider again.
        if (error instanceof JobResultPersistFailedError) {
            throw error;
        }

        // The Deployment is still being set up: wait for it like a cold start instead of
        // failing at once. Parked and re-driven with a backoff, bounded from submission.
        const waitSeconds = budget.signal.aborted
            ? null
            : provisioningWaitSeconds(error, {
                  queuedAt: stored.timing?.queuedAt,
                  pollAttempts: stored.pollAttempts,
              });
        if (waitSeconds !== null) {
            try {
                const parked = await markProcessing(tenantId, jobId, {
                    deadlineAt: new Date(Date.now() + heartbeatDeadlineMs(waitSeconds)).toISOString(),
                    pollAttempts: (stored.pollAttempts ?? 0) + 1,
                    lease: 'release',
                });
                const generation = currentPollGeneration(parked ?? leased ?? stored, payload);
                await redriveJob(payload, generation, waitSeconds);
                logger.info('Deployment not ready; job waits', { jobId, waitSeconds });
                return;
            } catch (parkError) {
                // Could not park: fall through and report the original failure.
                logger.warn('Could not park the job for the Deployment; failing it', {
                    jobId,
                    error: String(parkError),
                });
            }
        }

        // Relabelled only when the abort is what ended it: an SDK abort surfaces as an
        // unclassified AbortError, and a genuine failure that merely landed after the
        // abort keeps its own classification.
        const raw = toErrorOutcome(error);
        const outcome =
            budget.signal.aborted && !raw.recognised
                ? toErrorOutcome(new JobBudgetExceededError(payload.logicalModelId, remainingMs))
                : raw;
        logger.error('Job processing failed', {
            jobId,
            code: outcome.code,
            error: outcome.message,
        });

        try {
            await writeTerminalWithRetry(
                () =>
                    markFailed(tenantId, jobId, {
                        code: outcome.code,
                        message: outcome.message,
                    }),
                (writeError) => {
                    throw writeError as Error;
                },
            );
        } catch (updateError) {
            if (
                updateError instanceof JobTransitionError &&
                updateError.reason === 'already_terminal'
            ) {
                // Another delivery already recorded an outcome; leave it alone.
                logger.info('Job already terminal; not overwriting with this failure', { jobId });
                return;
            }
            logger.error('Failed to update job status to failed', {
                jobId,
                error: String(updateError),
            });
        }

        await recordDeploymentOutcome(tenantId, jobId, 'failed');
        // Both the billing fact and the control fact. Without the latter a paused
        // pipeline waits out its whole task timeout on a job already known to have
        // failed.
        await announceJobFailure(identity, outcome);
    }
}

/**
 * Prompt attribution a generation route stored on the request (`promptAttribution`,
 * see `application/generation-prompt.ts`), as ledger-row fields. Empty for a job
 * that did not name a prompt.
 */
function generationPromptAttribution(
    requestPayload: unknown,
): Pick<
    Parameters<typeof writeInvocationRecord>[0],
    'promptId' | 'promptVersion' | 'promptLabel' | 'promptRange' | 'contentDigest' | 'executionSource'
> {
    if (!requestPayload || typeof requestPayload !== 'object') return {};
    const attribution = (requestPayload as { promptAttribution?: unknown }).promptAttribution;
    if (!attribution || typeof attribution !== 'object') return {};
    const a = attribution as {
        promptId?: string;
        promptVersion?: string | null;
        promptLabel?: string | null;
        promptRange?: string | null;
        contentDigest?: string;
        executionSource?: string;
    };
    if (!a.promptId) return {};
    return {
        promptId: a.promptId,
        promptVersion: a.promptVersion ?? null,
        promptLabel: a.promptLabel ?? null,
        promptRange: a.promptRange ?? null,
        ...(a.contentDigest ? { contentDigest: a.contentDigest } : {}),
        ...(a.executionSource ? { executionSource: a.executionSource } : {}),
    };
}
