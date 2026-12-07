/**
 * Queued video analysis — TwelveLabs Pegasus as a provider-side task.
 *
 * Pegasus segmentation (`time_based_metadata`) exists only as an async task on
 * the TwelveLabs platform, and a long programme runs for minutes. So this is a
 * `pending`-capable processor, the same shape as `transcribe.ts` and
 * `embed-processor.ts`: submit on the first pickup, persist the task id, re-drive
 * the message until the task is terminal.
 *
 * It does NOT own a second invocation path. Every pickup runs the shared
 * `executeInvocation` — model resolution, policy, prompt compilation, the four
 * gates, credential lookup — and only the provider call at the end differs,
 * selected by the `providerTask` argument. That is what keeps a queued Pegasus
 * call governed by exactly the rules an inline one is, and it is why the
 * invocation record and `ModelInvoked` event are written once, by the pipeline,
 * when the task finishes.
 *
 * ## Double-billing
 *
 * The submit carries `Idempotency-Key: <jobId>`, which TwelveLabs documents for
 * analysis tasks as the way to prevent duplicate task creation. `jobId` is stable
 * across SQS redeliveries, so a crash between submitting and persisting the task id
 * resubmits with the same key rather than billing a second full pass over the
 * media per segment definition.
 *
 * ## Backpressure
 *
 * A retryable `PegasusError` (TwelveLabs 429 or 5xx) on submit or poll re-drives
 * the job with the handles it already has, instead of failing a task that may
 * still be running. The pickup ceiling bounds it either way.
 *
 * ## Amazon Bedrock
 *
 * The same job type serves Pegasus hosted on Bedrock, which has no task: the first
 * pickup makes ONE call that runs for the whole analysis (about six minutes for a
 * two-hour programme with three definitions). The pickup passes its Lambda's
 * deadline down so the call is abandoned with a verdict before the Lambda is
 * killed, and only a refusal that ran nothing (throttling, unavailability) is
 * re-driven — under its own, much smaller, bound.
 *
 * ## Lifecycle
 *
 * Both are adapters for the shared provider-task runner (`../provider-task.ts`), and
 * both go through `executeInvocation` on every call. TwelveLabs: start submits the
 * task and parks (no inline wait, so the Prompt Service is not re-asked on every
 * poll), each later pickup reads it once, 30 s apart, at most 180 pickups.
 * Bedrock: start is the whole call, so a pickup either finishes or is refused, and a
 * refusal parks (after `Retry-After` when the provider gives one) under the smaller
 * Bedrock bound.
 *
 * **bedrock-pegasus-1-5**
 */

import { Logger } from '@aws-lambda-powertools/logger';
import {
    executeInvocation,
    ProviderTaskPendingSignal,
    type InvocationSuccess,
} from '../../../application/execute-invocation.js';
import type { InvokeRequest } from '../../../api/models.js';
import type { CallerAttribution } from '../../../domain/events.js';
import {
    BEDROCK_PEGASUS_MAX_ATTEMPTS,
    VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS,
    VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS,
} from '../../../domain/job-deadlines.js';
import type { ProviderInvocationHandle } from '../../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../../infra/sqs-client.js';
import { PegasusError } from '../../../infra/pegasus-adapter.js';
import { runProviderTask, type ProviderTaskAdapter } from '../provider-task.js';

const logger = new Logger({ serviceName: 'models-video-analysis-processor' });

/**
 * Time kept back from the Lambda's remaining budget when a Bedrock call is started:
 * enough to write the verdict (result offload to S3, job record, events) after the
 * call is abandoned. The embedding processor keeps the same margin.
 */
const DEADLINE_HEADROOM_MS = 45_000;

interface StoredInvokeRequest {
    request: InvokeRequest;
    caller?: CallerAttribution;
}

export type VideoAnalysisOutcome =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          success: InvocationSuccess;
          providerInvocations: ProviderInvocationHandle[];
      };

/** Pegasus (TwelveLabs task, or one Bedrock call) as a provider task. */
function pegasusTask(
    payload: HydratedJobPayload,
    stored: StoredInvokeRequest,
    startTime: number,
    remainingMs: number | undefined,
): ProviderTaskAdapter<InvocationSuccess, InvocationSuccess> {
    const onBedrock = payload.provider === 'bedrock';
    const maxPickups = onBedrock ? BEDROCK_PEGASUS_MAX_ATTEMPTS : VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS;
    /** One pass through the shared invocation pipeline, resuming `handles` if any. */
    const invoke = (handles: readonly ProviderInvocationHandle[]) =>
        executeInvocation({
            request: stored.request,
            ctx: {
                tenantId: payload.tenantId,
                userId: payload.userId,
                correlationId: payload.jobId,
            },
            caller: stored.caller ?? {},
            invocationId: payload.jobId,
            mode: 'async',
            startTime,
            providerTask: { handles, idempotencyKey: payload.jobId },
            ...(remainingMs !== undefined
                ? { deadlineAt: Date.now() + Math.max(0, remainingMs - DEADLINE_HEADROOM_MS) }
                : {}),
        });
    return {
        name: 'pegasus',
        units: 1,
        webhook: 'none',
        policy: {
            inlineWaitMs: 0,
            resumeWaitMs: 0,
            backoff: { startMs: 5_000, maxMs: 5_000, growth: 1 },
            pollDelaySeconds: VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS,
            throttleDelaySeconds: VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS,
            maxPickups,
            tailReserveMs: DEADLINE_HEADROOM_MS,
        },
        async start() {
            try {
                return { state: 'done', result: await invoke([]) };
            } catch (error) {
                if (error instanceof ProviderTaskPendingSignal && error.handles[0]) {
                    return { state: 'started', handle: error.handles[0] };
                }
                throw error;
            }
        },
        async check(handle) {
            try {
                return { state: 'done', result: await invoke([handle]) };
            } catch (error) {
                if (error instanceof ProviderTaskPendingSignal) {
                    logger.info('Pegasus task still running; re-driving', {
                        jobId: payload.jobId,
                        taskId: handle.invocationArn,
                    });
                    return {
                        state: 'pending',
                        status: 'running',
                        handle: error.handles[0] ?? handle,
                    };
                }
                throw error;
            }
        },
        classify(error) {
            if (error instanceof PegasusError && error.retryable) {
                logger.warn('Pegasus refused or failed transiently; re-driving', {
                    jobId: payload.jobId,
                    provider: payload.provider,
                    code: error.code,
                    statusCode: error.statusCode,
                });
                // Honour TwelveLabs' Retry-After when it sends one: re-driving sooner
                // only spends a poll on a refusal.
                return {
                    kind: 'throttled',
                    ...(error.retryAfterSeconds && error.retryAfterSeconds > 0
                        ? { retryAfterSeconds: Math.ceil(error.retryAfterSeconds) }
                        : {}),
                };
            }
            return { kind: 'fatal' };
        },
        combine: ([success]) => success!,
        // A failed task arrives as a non-retryable PegasusError from the pipeline.
        failure: ([first]) =>
            new PegasusError(
                `Pegasus task failed: ${first!.reason}`,
                422,
                false,
                'PEGASUS_TASK_FAILED',
            ),
        timeout: ({ handles }) =>
            onBedrock
                ? // On Bedrock a pickup is one whole call, so the only re-drives are
                  // refusals that ran nothing; their bound is small and named.
                  new PegasusError(
                      `Amazon Bedrock refused Pegasus for this job ${maxPickups} times in a row (throttled or ` +
                          'unavailable); try again later or request a higher Pegasus quota',
                      429,
                      false,
                      'PEGASUS_RATE_LIMITED',
                  )
                : // The bound and the job deadline derived from it
                  // (`deadlineMsFor('video_analysis')`) cannot disagree. Applies with
                  // or without a task: a submit refused forever is bounded the same.
                  new PegasusError(
                      `Pegasus task '${handles[0]?.invocationArn ?? '(not started)'}' did not finish within ` +
                          `${VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS} polls (~${Math.round(
                              (VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS *
                                  VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS) /
                                  60,
                          )} minutes)`,
                      422,
                      false,
                      'PEGASUS_TASK_TIMEOUT',
                  ),
    };
}

/** Run one pickup of a queued video analysis. */
export async function processVideoAnalysis(
    payload: HydratedJobPayload,
    providerInvocations: readonly ProviderInvocationHandle[],
    pollAttempts: number,
    queuedAt?: string | null,
    remainingMs?: number,
): Promise<VideoAnalysisOutcome> {
    const stored = payload.requestPayload as unknown as StoredInvokeRequest;
    if (!stored?.request) {
        throw new Error(`Job '${payload.jobId}' has no stored invoke request; cannot execute`);
    }

    // From when the job was QUEUED, not when this pickup started: a Pegasus task is
    // polled across many pickups, and the last one alone lasts about a second, which
    // is what every video analysis reported as its latency (and the Prompt Service's
    // usage view averaged).
    const queuedMs = queuedAt ? Date.parse(queuedAt) : Number.NaN;
    const startTime = Number.isFinite(queuedMs) && queuedMs <= Date.now() ? queuedMs : Date.now();

    const outcome = await runProviderTask(
        pegasusTask(payload, stored, startTime, remainingMs),
        payload,
        {
            providerInvocations,
            pollAttempts,
            remainingMs: remainingMs ?? 15 * 60_000,
        },
    );
    if (outcome.state === 'pending') {
        return {
            outcome: 'pending',
            providerInvocations: outcome.providerInvocations,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        };
    }
    return {
        outcome: 'done',
        success: outcome.output,
        providerInvocations: outcome.providerInvocations.map((handle) => ({
            ...handle,
            status: 'Completed',
        })),
    };
}
