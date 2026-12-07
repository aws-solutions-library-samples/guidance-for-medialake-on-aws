/**
 * Asynchronous embedding processor.
 *
 * Drives Bedrock `StartAsyncInvoke` for TwelveLabs Marengo — the only models that
 * embed video, audio and image, and models with no synchronous entry point at all
 * — and normalizes the result into the same `EmbeddingResult[]` the inline path
 * returns.
 *
 * ## Why this is a resumable poll loop rather than a wait
 *
 * Three facts force the shape:
 *
 *   1. Marengo is `StartAsyncInvoke`-only, so the result is never in the response.
 *   2. Bedrock publishes **no** EventBridge event for `StartAsyncInvoke`
 *      (EventBridge covers model-customization and batch-inference jobs), so
 *      nothing can wake us on completion — the state must be polled.
 *   3. A video embed routinely runs longer than this worker's 5-minute budget.
 *
 * So the worker polls within a budget, and when the budget runs out it re-enqueues
 * the job with a delay and returns. The provider invocation ARNs live on the job
 * record, so the next pickup resumes the *same* provider work. Starting fresh
 * would double the provider bill and produce two sets of vectors for one asset.
 *
 * Re-driving with an explicit delayed SQS send — rather than by throwing and
 * letting the message return — matters: a throw counts against `maxReceiveCount`
 * and would DLQ a perfectly healthy long job on its third poll.
 *
 * The same re-drive handles a throttle at START. Marengo's async admission is
 * tight (the account quota is 10 by default), so a bulk ingest gets a burst of
 * `StartAsyncInvoke` accepted and then Bedrock refuses further ones with
 * `ThrottlingException` for minutes at a time. That is backpressure — nothing
 * started, nothing billed — so the job waits its turn on the queue instead of
 * failing.
 *
 * ## Lifecycle
 *
 * Both transports (Bedrock `StartAsyncInvoke`, TwelveLabs embed tasks) are
 * fan-out adapters for the shared provider-task runner (`provider-task.ts`): one
 * unit per item, each handle persisted as it starts, polled every 10 s within the
 * pickup's budget, re-driven every 60 s, at most 100 pickups. Bedrock starts carry
 * `clientRequestToken: {jobId}-{index}`, so a start repeated after a crash returns
 * the same invocation instead of billing a second one.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import {
    getAsyncInvoke,
    readAsyncOutputDocuments,
    startAsyncInvoke,
} from '../../infra/bedrock-async-invoke.js';
import { buildMarengoModelInput, isMarengoModel } from '../../infra/marengo-embed.js';
import { markProcessing } from '../../infra/invocation-repository.js';
import { isThrottlingError } from '../../infra/aws-errors.js';
import { runProviderTask, type ProviderTaskAdapter } from './provider-task.js';
import { runtimeTeiEmbedTask, type RuntimeEmbedVectors } from './runtime-embed.js';
import { resolveKeyedProviderCredentials } from '../../application/provider-credentials.js';
import { TwelveLabsApiError } from '../../infra/twelvelabs-client.js';
import {
    createTwelveLabsEmbedTask,
    getTwelveLabsEmbedTask,
    taskInputTokens,
} from '../../infra/twelvelabs-embed.js';
import {
    EMBED_MAX_POLL_ATTEMPTS,
    EMBED_REQUEUE_DELAY_SECONDS,
} from '../../domain/job-deadlines.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import { embedUsage, normalizeItemEmbeddings, resolveDimension } from '../../domain/embed-normalizer.js';
import type {
    UsageUnit,
    EmbedItem,
    EmbeddingResult,
    UsageQuantities,
} from '../../domain/models.js';

const logger = new Logger({ serviceName: 'embed-processor' });

/** Seconds between polls inside one worker invocation. */
const POLL_INTERVAL_SECONDS = 10;

/**
 * Milliseconds of headroom left before the Lambda deadline.
 *
 * Reserved for the final job-record write, the re-drive send and the completion
 * event. Losing the race here is the one failure that strands a job: the provider
 * work continues, but nothing records the handles, so the next poll cannot find it.
 */
const DEADLINE_HEADROOM_MS = 45_000;

/** Delay applied when re-driving a still-running job. */
const REQUEUE_DELAY_SECONDS = EMBED_REQUEUE_DELAY_SECONDS;

/** Hard ceiling on pickups for one job (≈ 100 minutes of provider time). */
const MAX_POLL_ATTEMPTS = EMBED_MAX_POLL_ATTEMPTS;

/**
 * Re-drive delay when Bedrock refuses to START an invocation with a throttle.
 *
 * Marengo's async admission is tight — the account quota `On-demand InvokeModel
 * async concurrent requests for TwelveLabs Marengo Embed 3.0` is 10 by default —
 * so a bulk ingest that fans out dozens of embedding jobs gets a burst of
 * `StartAsyncInvoke` accepted and then every further one refused with a
 * `ThrottlingException` for several minutes. Observed in a dev environment: ten starts
 * admitted over six minutes, then 25 refusals in a row, then ten more admitted —
 * and every refused job had been failed permanently within a second with
 * `INTERNAL_ERROR: Too many requests`.
 *
 * That refusal is backpressure, not failure: nothing was started, nothing was
 * billed, and admission resumes on Bedrock's clock. So the job goes back on the
 * queue and tries again — the same re-drive the poll loop already uses for a
 * long-running invocation. Bounded by the same pickup ceiling, so a throttle that
 * never lifts still ends as `EMBED_JOB_TIMEOUT` rather than forever.
 *
 * Shorter than the poll re-drive, with jitter: admission reopens a few slots at a
 * time, and twenty jobs waking on the same second would take a few and refuse
 * the rest again. Capped at the poll delay so the job-deadline derivation in
 * `job-deadlines.ts` (attempts × poll delay) stays an upper bound on wall-clock
 * time.
 */
const THROTTLE_REQUEUE_MIN_SECONDS = 30;
const THROTTLE_REQUEUE_MAX_SECONDS = EMBED_REQUEUE_DELAY_SECONDS;

/** Re-exported for callers and tests that import it from here. */
export { isThrottlingError };

/** Jittered delay for a throttled re-drive. */
function throttleRequeueDelaySeconds(): number {
    const span = THROTTLE_REQUEUE_MAX_SECONDS - THROTTLE_REQUEUE_MIN_SECONDS;
    return THROTTLE_REQUEUE_MIN_SECONDS + Math.floor(Math.random() * (span + 1));
}

export interface EmbedJobPending {
    outcome: 'pending';
    providerInvocations: ProviderInvocationHandle[];
    requeueDelaySeconds: number;
}

export interface EmbedJobCompleted {
    outcome: 'completed';
    result: Record<string, unknown>;
    providerInvocations: ProviderInvocationHandle[];
    /**
     * Billable quantities derived from the items and the provider's clip ranges,
     * plus the dimensions that are billable but were not measured.
     *
     * Carried out of the processor so the worker — which can read the catalog rate
     * — prices it. Async embedding previously reported `estimatedCostUsd: 0` and
     * published no usage event at all, which is why video and image embedding
     * spend did not appear in any cost surface.
     */
    usage: UsageQuantities;
    /** Units this job bills on, so an unmeasured one makes the cost unknown. */
    expected: UsageUnit[];
    /** Units whose quantity is a floor because only some items reported ranges. */
    incomplete: UsageUnit[];
}

export type EmbedJobOutcome = EmbedJobPending | EmbedJobCompleted;

/** Raised when a provider invocation reports failure. */
export class EmbedJobFailedError extends Error {
    readonly code = 'EMBED_PROVIDER_FAILED';
    constructor(message: string) {
        super(message);
        this.name = 'EmbedJobFailedError';
    }
}

/** Raised when a job exceeds its pickup ceiling without completing. */
export class EmbedJobTimeoutError extends Error {
    readonly code = 'EMBED_JOB_TIMEOUT';
    constructor(attempts: number) {
        super(
            `Embedding job did not complete within ${attempts} polling attempts; ` +
                'the provider invocation is still running or was abandoned.',
        );
        this.name = 'EmbedJobTimeoutError';
    }
}

/** Read the embed items out of a job payload (`items`, as the embed route stores it). */
function itemsOf(payload: Record<string, unknown>): EmbedItem[] {
    const raw = payload.items;
    return Array.isArray(raw) ? (raw as EmbedItem[]) : [];
}

/** The embed options the Marengo builder understands, off the stored request.
 *
 * Widened past `dimension` so the phase-2 parameters survive the async round trip.
 * The request is persisted when the job is created and read back here on pickup, so
 * an option this function does not name is silently dropped — the invocation would
 * be started with the model's defaults and nothing would say the caller's
 * `embeddingOptions` had been ignored.
 */
function optionsOf(payload: Record<string, unknown>): {
    dimension?: number;
    embeddingOptions?: string[];
    embeddingScopes?: string[];
    segmentation?: { method: 'dynamic' | 'fixed'; minDurationSec?: number; durationSec?: number };
    fused?: boolean;
} {
    const options = payload.options;
    return typeof options === 'object' && options !== null
        ? (options as ReturnType<typeof optionsOf>)
        : {};
}

/** The runner's policy for embedding jobs (both transports). */
const EMBED_POLICY = {
    // Poll for as long as the pickup allows, then re-drive: a video embed routinely
    // outlives one invocation, and nothing wakes us on completion.
    inlineWaitMs: Number.POSITIVE_INFINITY,
    resumeWaitMs: Number.POSITIVE_INFINITY,
    backoff: { startMs: POLL_INTERVAL_SECONDS * 1000, maxMs: POLL_INTERVAL_SECONDS * 1000, growth: 1, jitterMs: 0 },
    pollDelaySeconds: REQUEUE_DELAY_SECONDS,
    throttleDelaySeconds: throttleRequeueDelaySeconds,
    maxPickups: MAX_POLL_ATTEMPTS,
    tailReserveMs: DEADLINE_HEADROOM_MS,
} as const;

/** Persist after each start, with this pickup counted, so a crash cannot lose a running invocation. */
function persistFor(payload: HydratedJobPayload, pollAttempts: number) {
    return async (handles: ProviderInvocationHandle[]) => {
        await markProcessing(payload.tenantId, payload.jobId, {
            providerInvocations: handles,
            pollAttempts: pollAttempts + 1,
        });
    };
}

const failureOf = (failed: { handle: ProviderInvocationHandle; reason: string }[]) =>
    new EmbedJobFailedError(
        `Provider embedding failed — ${failed.map((f) => `${f.handle.itemId}: ${f.reason}`).join('; ')}`,
    );

/**
 * Bedrock `StartAsyncInvoke` for Marengo: one invocation per item.
 *
 * A quota refusal (`ThrottlingException`) stops the fan-out and parks the job:
 * the handles started so far are kept, and the next pickup starts the rest once the
 * quota frees. Nothing was started for the refused item, so retrying it cannot
 * double-bill. A unit's result is its completed handle; the outputs are read only
 * when every item has finished, so a partial read cannot store half an asset.
 */
function bedrockEmbedTask(
    payload: HydratedJobPayload,
    items: readonly EmbedItem[],
): ProviderTaskAdapter<ProviderInvocationHandle, EmbedJobCompleted> {
    const options = optionsOf(payload.requestPayload);
    // Marengo 3.0 REQUIRES s3Location.bucketOwner on every media reference (a
    // confused-deputy guard). All embeddable media lives in this deployment's
    // own buckets, so CDK wires the stack account in at deploy time
    // (models_service.py sets MEDIA_BUCKET_OWNER_ACCOUNT_ID = stack.account).
    // When the variable is absent the builder REFUSES to construct the request,
    // naming the missing field — it does not build one and let Bedrock reject it,
    // because Bedrock reports a missing bucketOwner as a schema failure against
    // the whole request and names no field.
    const bucketOwner = process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID || undefined;
    return {
        name: 'bedrock-async-embed',
        units: items.length,
        webhook: 'none',
        policy: EMBED_POLICY,
        async start(index) {
            const item = items[index]!;
            const modelInput = buildMarengoModelInput(item, {
                dimension: options.dimension,
                embeddingOptions: options.embeddingOptions,
                embeddingScopes: options.embeddingScopes,
                segmentation: options.segmentation,
                fused: options.fused,
                bucketOwner,
                // So the builder can validate the request against what this model
                // DECLARES it accepts, rather than against a list hardcoded there.
                providerModelId: payload.providerModelId,
            });
            const started = await startAsyncInvoke({
                region: payload.region,
                modelId: payload.providerModelId,
                modelInput,
                tenantId: payload.tenantId,
                // One provider output prefix per (job, item) so a multi-item job's
                // outputs never overwrite each other under a shared prefix.
                jobId: `${payload.jobId}/${index}`,
                // Always `{jobId}-{index}`, even for one item: the key every embed job has
                // been started with, so a redelivery across a deploy still matches.
                clientRequestToken: `${payload.jobId}-${index}`,
            });
            return {
                state: 'started',
                handle: {
                    itemIndex: index,
                    itemId: item.id,
                    invocationArn: started.invocationArn,
                    outputS3Uri: started.outputS3Uri,
                    status: 'InProgress',
                },
            };
        },
        async check(handle) {
            const state = await getAsyncInvoke(payload.region, handle.invocationArn);
            // Bedrock echoes the output location; prefer its answer over ours so a
            // model that nests its output deeper than we asked still resolves.
            const next = {
                ...handle,
                failureMessage: state.failureMessage,
                outputS3Uri: state.outputS3Uri ?? handle.outputS3Uri,
            };
            if (state.status === 'Failed') {
                return {
                    state: 'failed',
                    reason: state.failureMessage ?? 'unspecified provider failure',
                    handle: next,
                };
            }
            if (state.status === 'Completed') return { state: 'done', result: next, handle: next };
            return { state: 'pending', status: state.status, handle: next };
        },
        completed: async (handle) => handle,
        classify(error) {
            if (isThrottlingError(error)) {
                logger.warn('Bedrock throttled an embedding call (quota); re-driving', {
                    jobId: payload.jobId,
                    errorName: error instanceof Error ? error.name : 'UnknownError',
                });
                return { kind: 'throttled' };
            }
            return { kind: 'fatal' };
        },
        async combine(_results, handles) {
            return completedOutcome(payload, items, handles, await collectResults(items, handles));
        },
        failure: failureOf,
        timeout: ({ pickups }) => new EmbedJobTimeoutError(pickups),
    };
}

/**
 * Read every completed invocation's output and normalize it, in request order.
 *
 * A Marengo video invocation writes many clip embeddings; each contributes several
 * consecutive `EmbeddingResult`s for the same item id, distinguished by
 * `metadata.startMs`/`endMs`. That relaxation of "one result per item" is the
 * documented contract — see `domain/embed-normalizer.ts`.
 */
async function collectResults(
    items: readonly EmbedItem[],
    handles: readonly ProviderInvocationHandle[],
): Promise<EmbeddingResult[]> {
    const embeddings: EmbeddingResult[] = [];
    for (const handle of handles) {
        const item = items[handle.itemIndex];
        if (!item) continue;
        const documents = await readAsyncOutputDocuments(handle.outputS3Uri);
        for (const document of documents) {
            embeddings.push(...normalizeItemEmbeddings(item, document));
        }
    }
    return embeddings;
}

function completedOutcome(
    payload: HydratedJobPayload,
    items: readonly EmbedItem[],
    handles: ProviderInvocationHandle[],
    embeddings: EmbeddingResult[],
    reportedTokens?: number,
): EmbedJobCompleted {
    const { usage, expected, incomplete } = embedUsage(
        items,
        embeddings,
        reportedTokens !== undefined ? { reportedTokens } : undefined,
    );
    logger.info('Embedding job completed', {
        jobId: payload.jobId,
        provider: payload.provider,
        itemCount: items.length,
        vectorCount: embeddings.length,
        usage,
        expectedUnits: expected,
        incompleteUnits: incomplete,
    });
    return {
        outcome: 'completed',
        providerInvocations: handles,
        usage,
        expected,
        incomplete,
        result: {
            embeddings,
            dimension: resolveDimension(embeddings),
            provider: {
                id: payload.provider,
                modelId: payload.providerModelId,
                region: payload.region,
            },
            // `units` stays the item count for the response contract. The cost is
            // deliberately NOT in this payload: the worker prices the usage above
            // against the catalog rate, and a second cost written here (previously
            // a hardcoded 0) would be the number a reader trusts and the wrong one.
            usage: { units: items.length },
        },
    };
}

/**
 * Drive one pickup of an embedding job to completion or to a re-drive.
 *
 * @param payload - The SQS job payload.
 * @param existingHandles - Provider handles already recorded on the job record.
 * @param pollAttempts - How many times this job has been picked up before.
 * @param remainingMs - Lambda time remaining, used to bound the poll loop.
 */
export async function processEmbedding(
    payload: HydratedJobPayload,
    existingHandles: readonly ProviderInvocationHandle[],
    pollAttempts: number,
    remainingMs: number,
): Promise<EmbedJobOutcome> {
    const items = itemsOf(payload.requestPayload);
    if (items.length === 0) {
        throw new EmbedJobFailedError('Embedding job carries no input items');
    }

    // TwelveLabs SaaS Marengo is a different transport entirely (HTTP tasks, not
    // Bedrock StartAsyncInvoke), with the same resumable contract. A self-hosted
    // `internal` model runs on its pinned SageMaker async Deployment (tei-async).
    let adapter: ProviderTaskAdapter<unknown, EmbedJobCompleted>;
    if (payload.provider === 'internal') {
        adapter = withVectors(runtimeTeiEmbedTask(payload, items), payload, items);
    } else if (payload.provider === 'twelvelabs') {
        const credentials = await resolveKeyedProviderCredentials(payload.tenantId, 'twelvelabs');
        adapter = twelveLabsEmbedTask(payload, items, credentials) as ProviderTaskAdapter<
            unknown,
            EmbedJobCompleted
        >;
    } else {
        if (!isMarengoModel(payload.providerModelId)) {
            throw new EmbedJobFailedError(
                `Model '${payload.providerModelId}' has no asynchronous embedding adapter. ` +
                    'Asynchronous embedding is implemented for TwelveLabs Marengo only.',
            );
        }
        adapter = bedrockEmbedTask(payload, items) as ProviderTaskAdapter<unknown, EmbedJobCompleted>;
    }

    // Count this pickup BEFORE polling. A pickup holds the worker for up to its whole
    // budget polling, and a worker that dies mid-poll (timeout, OOM) writes nothing on
    // the way out, so without this a repeatedly-lost worker never advances toward the
    // pickup ceiling. Starts write the count too (`persistFor`); this covers resumes.
    if (existingHandles.length > 0) {
        await persistFor(payload, pollAttempts)([...existingHandles]);
    }

    const outcome = await runProviderTask(adapter, payload, {
        providerInvocations: existingHandles,
        pollAttempts,
        remainingMs,
        persistHandles: persistFor(payload, pollAttempts),
    });
    if (outcome.state === 'pending') {
        logger.info('Embedding job still running; re-driving', {
            jobId: payload.jobId,
            pollAttempts: pollAttempts + 1,
            started: outcome.providerInvocations.length,
            items: items.length,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        });
        return {
            outcome: 'pending',
            providerInvocations: outcome.providerInvocations,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        };
    }
    return outcome.output;
}

/**
 * The runtime adapter's checked vectors as the processor's completed outcome: one whole-item
 * vector per item, in item order, priced like every other embedding job.
 */
function withVectors(
    task: ProviderTaskAdapter<RuntimeEmbedVectors, RuntimeEmbedVectors>,
    payload: HydratedJobPayload,
    items: readonly EmbedItem[],
): ProviderTaskAdapter<unknown, EmbedJobCompleted> {
    return {
        ...(task as unknown as ProviderTaskAdapter<unknown, EmbedJobCompleted>),
        combine: (results: unknown[], handles: ProviderInvocationHandle[]) => {
            const [result] = results as RuntimeEmbedVectors[];
            const embeddings: EmbeddingResult[] = result!.vectors.map((vector, index) => ({
                id: items[index]!.id,
                vector,
                metadata: { dim: result!.dimension, scope: 'whole' },
            }));
            const done = completedOutcome(
                payload,
                items,
                handles.map((h) => ({ ...h, status: 'Completed' as const })),
                embeddings,
            );
            // A self-hosted endpoint bills by the instance hour, so the job is priced on the
            // engine's compute seconds at that rate (perComputeSecond); TEI reports no tokens.
            if (result!.computeSeconds === undefined) return done;
            return {
                ...done,
                usage: { ...done.usage, computeSeconds: result!.computeSeconds },
                expected: [...done.expected.filter((u) => u !== 'inputTokens'), 'computeSeconds'],
                incomplete: done.incomplete.filter((u) => u !== 'inputTokens'),
            };
        },
    };
}

/** Marker in `outputS3Uri` for a TwelveLabs task handle (there is no S3 output). */
const TWELVELABS_TASK_MARKER = 'twelvelabs-embed-task';

/**
 * TwelveLabs SaaS embedding: one Embed API v2 task per item.
 *
 * Each submit also sends `Idempotency-Key: {jobId}-{index}`, but that is a
 * best-effort guard: TwelveLabs documents the header for analysis tasks, not for
 * embed tasks. A crash in the window between a successful submit and the handle
 * write can therefore still start a second task on redelivery.
 *
 * Rate limiting (429) and provider 5xx are BACKPRESSURE, not failure — TwelveLabs
 * meters Marengo 3.5 by input tokens per content type — so a retryable transport
 * error parks the job with the handles collected so far, exactly as a Bedrock
 * `ThrottlingException` does.
 *
 * A unit's result is the task body: its `data[]` entries (`embedding`,
 * `embedding_option`, `embedding_scope`, `start_sec`, `end_sec`) are a shape
 * `normalizeItemEmbeddings` already reads, so the vectors come out in exactly the
 * envelope the Bedrock path produces and `store-embeddings` needs no provider
 * branch. A task an earlier pickup saw ready is fetched again for its body.
 */
function twelveLabsEmbedTask(
    payload: HydratedJobPayload,
    items: readonly EmbedItem[],
    credentials: Awaited<ReturnType<typeof resolveKeyedProviderCredentials>>,
): ProviderTaskAdapter<Record<string, unknown>, EmbedJobCompleted> {
    const options = optionsOf(payload.requestPayload);
    const body = async (handle: ProviderInvocationHandle) => {
        const state = await getTwelveLabsEmbedTask({ credentials, taskId: handle.invocationArn });
        return state;
    };
    return {
        name: 'twelvelabs-embed',
        units: items.length,
        webhook: 'none',
        policy: EMBED_POLICY,
        async start(index) {
            const item = items[index]!;
            const { taskId } = await createTwelveLabsEmbedTask({
                credentials,
                providerModelId: payload.providerModelId,
                item,
                options,
                idempotencyKey: `${payload.jobId}-${index}`,
            });
            return {
                state: 'started',
                handle: {
                    itemIndex: index,
                    itemId: item.id,
                    invocationArn: taskId,
                    outputS3Uri: TWELVELABS_TASK_MARKER,
                    status: 'InProgress',
                },
            };
        },
        async check(handle) {
            const state = await body(handle);
            if (state.status === 'failed') {
                return { state: 'failed', reason: state.failureMessage ?? 'unspecified provider failure' };
            }
            if (state.status === 'ready') return { state: 'done', result: state.body };
            return { state: 'pending', status: state.status };
        },
        async completed(handle) {
            const state = await body(handle);
            if (state.status !== 'ready') {
                throw new EmbedJobFailedError(
                    `TwelveLabs task '${handle.invocationArn}' was ready and is now '${state.status}'`,
                );
            }
            return state.body;
        },
        classify(error) {
            if (isRetryableTwelveLabsError(error)) {
                logger.warn('TwelveLabs refused or failed transiently; re-driving', {
                    jobId: payload.jobId,
                    statusCode: error.statusCode,
                    providerCode: error.providerCode,
                });
                return {
                    kind: 'throttled',
                    ...(error.retryAfterSeconds !== undefined
                        ? { retryAfterSeconds: error.retryAfterSeconds }
                        : {}),
                };
            }
            return { kind: 'fatal' };
        },
        combine(bodies, handles) {
            const embeddings: EmbeddingResult[] = [];
            let reportedTokens: number | undefined;
            for (const handle of handles) {
                const item = items[handle.itemIndex];
                const taskBody = bodies[handle.itemIndex];
                if (!item || !taskBody) continue;
                embeddings.push(...normalizeItemEmbeddings(item, taskBody));
                const tokens = taskInputTokens(taskBody);
                if (tokens !== undefined) reportedTokens = (reportedTokens ?? 0) + tokens;
            }
            return completedOutcome(payload, items, handles, embeddings, reportedTokens);
        },
        failure: failureOf,
        timeout: ({ pickups }) => new EmbedJobTimeoutError(pickups),
    };
}

/** A TwelveLabs 429 / 5xx: worth another pickup, never a job failure. */
function isRetryableTwelveLabsError(error: unknown): error is TwelveLabsApiError {
    return error instanceof TwelveLabsApiError && error.retryable;
}
