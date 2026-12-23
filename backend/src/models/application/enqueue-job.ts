/**
 * The one path from "a caller asked for this" to "a job is on the queue".
 *
 * Three routes previously carried near-identical copies of this — `generate-image`,
 * `batch` and the async branch of `embed` all ran validate → resolve → policy →
 * `createJob` → `submitJob` → 202, and `/invoke` now needs a fourth. Copies drift:
 * `embed` alone had learned to mark a job failed when the enqueue itself failed,
 * so the other two could still answer 202 for a job that nothing would ever
 * process, and a caller would poll `statusUrl` on `queued` forever.
 *
 * Everything here is transport-agnostic and raises typed errors, so the HTTP
 * routes render them through the shared classifier.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { CallerContext } from '../domain/events.js';
import type { InvocationType } from '../domain/events.js';
import { isBedrockPegasus } from '../domain/bedrock-families.js';
import {
    coerceModelReference,
    modelReferenceLabel,
    resolveModelReference,
} from '../domain/catalog-resolver.js';
import type { JobStatus, RequestContext as DomainRequestContext } from '../domain/models.js';
import { validateModelPolicy } from '../domain/policy-checker.js';
import { getModelPolicy } from '../infra/catalog-repository.js';
import {
    createJob,
    getJob,
    JobAlreadyExistsError,
    markFailed,
} from '../infra/invocation-repository.js';
import { resolvePrompt } from '../infra/prompt-resolver.js';
import { submitJob } from '../infra/sqs-client.js';
import { prepareAudioShakeRequest } from './audioshake-targets.js';
import {
    InvocationInputError,
    ModelAccessRequiredError,
    ModelNotInvocableError,
    ModelRemovedError,
    CapabilityNotDeclaredError,
    assertSpeechCapability,
} from './errors.js';
import {
    SegmentContractError,
    checkSegmentPrompt,
    type StoredSegmentRequest,
} from '../infra/profiles/sam-async.js';
import {
    SeedvrContractError,
    buildSeedvrRequest,
    upscaleSource,
    type StoredUpscaleRequest,
} from '../infra/profiles/seedvr-async.js';
import { deadlineMsFor, queueAllowanceMs } from '../domain/job-deadlines.js';
import { AWS_TRANSCRIBE_PROVIDER_ID } from '../infra/transcribe-jobs.js';
import { jobIdForKey } from './idempotency.js';
import {
    RunGenerationLimitError,
    RunIdRequiredError,
    PipelineMismatchError,
    isSignedPipelineNode,
    isCountedCall,
    releaseGenerationSlot,
    takeGenerationSlot,
    type CallerPrincipal,
} from './run-generation-cap.js';
import { getMaxGenerationsPerRun } from '../infra/tenants-client.js';

const logger = new Logger({ serviceName: 'models-enqueue-job' });

/**
 * Raised when the job row exists but the queue would not take the message.
 *
 * A 503 rather than a 500, and a distinct type, because the job has been marked
 * failed and the correct caller behaviour is to retry the submission. Answering
 * 202 here would promise a job that nothing will ever pick up.
 */
export class JobEnqueueFailedError extends Error {
    readonly code = 'JOB_ENQUEUE_FAILED';
    readonly statusCode = 503;

    constructor(readonly jobId: string) {
        super('Could not queue the job. Retry the request.');
        this.name = 'JobEnqueueFailedError';
    }
}

/** A prompt reference, as the request supplied it (prompts v3 `PromptRefSchema`). */
interface PromptReference {
    type: 'prompt_service';
    promptRef?: {
        promptId: string;
        range?: string;
        label?: string;
        version?: string;
        draft?: boolean;
    };
    inline?: Record<string, unknown>;
    variables?: Record<string, unknown>;
}

/**
 * Write the pinned reference where the worker reads it.
 *
 * The invoke route stores `{ request, caller }` and its worker runs
 * `stored.request`; batch and the generation routes store the request at the top
 * level. The pin used to be written at the top level unconditionally, so for an
 * invoke job it was never read and the worker compiled the label again.
 */
export function pinPromptInto(
    requestPayload: Record<string, unknown>,
    pinned: PromptReference,
): Record<string, unknown> {
    const nested = requestPayload.request;
    if (nested && typeof nested === 'object' && !Array.isArray(nested)) {
        return {
            ...requestPayload,
            request: { ...(nested as Record<string, unknown>), prompt: pinned },
        };
    }
    return { ...requestPayload, prompt: pinned };
}

export interface EnqueueJobArgs {
    ctx: DomainRequestContext;
    /** Who owns the job. */
    userId: string;
    invocationType: InvocationType;
    /**
     * Who is submitting, from the request that is enqueueing.
     *
     * Carried onto the job so the ledger row written minutes later by the worker
     * names the same caller a synchronous invocation would have. Optional because
     * not every submitter identifies itself, and an absent caller is recorded as
     * unattributed rather than guessed at.
     */
    sourceService?: string;
    callerContext?: CallerContext;
    /**
     * The signed caller (authorizer `principalType` / `principalId`). Decides,
     * with `sourceService`, whether the per-run generation cap counts this job.
     * See `run-generation-cap.ts`.
     */
    principal?: CallerPrincipal;
    /** The model reference exactly as the caller wrote it. */
    model: unknown;
    /**
     * What the worker needs to run the job. Stored on the record, NOT sent on the
     * queue — see `infra/sqs-client.ts` for why the message is only a pointer.
     */
    requestPayload: Record<string, unknown>;
    /**
     * A prompt this job will execute. Its version is pinned here so the worker
     * compiles what was validated.
     */
    prompt?: PromptReference | null;
    /** De-duplication key; when present the job id is derived from it. */
    idempotencyKey?: string | null;
    /** Advisory hint for the caller's polling interval. */
    estimatedCompletionSeconds: number;
    /** How long the job may run before a reader should call it dead. */
    deadlineMs?: number;
}

export interface EnqueueJobResult {
    jobId: string;
    /**
     * `queued` for a new job. For a DEDUPLICATED submission, the existing job's real
     * status: a caller retrying after its job failed must be able to see that the key
     * it presented names a dead job (and resubmit under a fresh key) instead of being
     * told `queued` and waiting on a job nothing will ever finish.
     */
    status: JobStatus;
    /** The existing job's error, when a deduplicated submission matched a failed job. */
    error?: { code: string; message: string };
    statusUrl: string;
    estimatedCompletionSeconds: number;
    /** True when this returned an existing job rather than creating one. */
    deduplicated: boolean;
    /**
     * The model this job actually RESOLVED to, as recorded on the job.
     *
     * Returned because the reference the caller sent may be an alias, and an alias
     * can be re-pointed between submission and collection — so a submitter that
     * records what it invoked has to be told, not left to echo back the alias it
     * asked for. The inline path has always reported this in its `provider` block;
     * a queued submission answering only `{jobId, status}` meant every async
     * caller's provenance silently degraded to the alias name.
     */
    provider: {
        id: string;
        modelId: string;
        region: string;
    };
}

/**
 * Default job deadline.
 *
 * Derived per invocation type rather than flat. A flat ceiling was wrong in a way
 * that mattered: it applied the worker's 15-minute Lambda limit to async embedding,
 * which legitimately re-drives itself for up to an hour and forty minutes, so a
 * healthy Marengo video embed read as failed while it was still running and still
 * billing. See `domain/job-deadlines.ts`.
 */
// (no flat constant: the deadline is a function of the job type)

/** The `mode` of the `/invoke` request stored on a job payload, if any. */
function requestModeOf(requestPayload: unknown): string | undefined {
    if (!requestPayload || typeof requestPayload !== 'object') return undefined;
    const wrapper = requestPayload as { request?: unknown };
    const request = (wrapper.request ?? requestPayload) as { mode?: unknown };
    return typeof request?.mode === 'string' ? request.mode : undefined;
}

/** Whether the stored `/invoke` request asked for diarization. */
function requestDiarizeOf(requestPayload: unknown): boolean | undefined {
    if (!requestPayload || typeof requestPayload !== 'object') return undefined;
    const wrapper = requestPayload as { request?: unknown };
    const request = (wrapper.request ?? requestPayload) as { input?: { diarize?: unknown } };
    const diarize = request?.input?.diarize;
    return typeof diarize === 'boolean' ? diarize : undefined;
}

/**
 * Refine the requested invocation type once the provider is known.
 *
 * Exists for exactly one case, and it is not cosmetic: the stored type selects
 * both the worker's processor and the job's deadline. A queued
 * `mode: 'audio-transcribe'` against `aws-transcribe` must reach the batch
 * processor (submit, then re-drive until Transcribe finishes) and must carry the
 * batch deadline, which is derived from that poll loop rather than from the
 * worker's Lambda ceiling. The same mode against fal, Meta or an internal
 * transport must stay `chat`, because those run to completion inside the worker
 * through the ordinary invocation pipeline.
 *
 * Anything already narrowed by the route (`audio_separation`, `audio_structure`,
 * `image_generation`, …) is returned untouched.
 */
export function effectiveInvocationType(
    requested: InvocationType,
    mode: string | undefined,
    providerId: string,
    model?: {
        providerModelId: string;
        inputModalities?: string[];
        outputModalities?: string[];
        transport?: string;
    },
): InvocationType {
    if (
        requested === 'chat' &&
        mode === 'audio-transcribe' &&
        providerId === AWS_TRANSCRIBE_PROVIDER_ID
    ) {
        return 'audio_transcription';
    }
    // An AudioShake lyric transcription is a task on AudioShake's platform, submitted
    // and then polled, so it takes the transcription type — and with it the processor
    // that holds a pending job, and the AudioShake deadline.
    if (requested === 'chat' && mode === 'audio-transcribe' && providerId === 'audioshake') {
        return 'audio_transcription';
    }
    // A self-hosted (internal) transcription model on a SageMaker ASYNC endpoint —
    // MOSS — is submit-then-poll like Amazon Transcribe, not a one-shot call inside
    // the worker. It takes `audio_transcription` so it reaches the transport branch
    // of that processor (the SageMaker provider task) and the AUDIO SageMaker deadline
    // rather than the worker's Lambda ceiling. The internal-LAMBDA transcription
    // models (Whisper) are deliberately NOT here: they run to completion in one call
    // through the ordinary invocation pipeline, so they stay `chat`.
    if (
        requested === 'chat' &&
        mode === 'audio-transcribe' &&
        providerId === 'internal' &&
        model?.transport === 'internal-sagemaker'
    ) {
        return 'audio_transcription';
    }
    // A self-hosted LLM (vllm-async) is a SageMaker async endpoint: submit, then
    // poll. `chat` would hand it to the one-shot invoke processor, which has no transport for
    // it; `text_generation` reaches the processor that parks while the GPU scales from zero.
    if (
        requested === 'chat' &&
        (mode === undefined || mode === 'chat') &&
        providerId === 'internal' &&
        model?.transport === 'internal-sagemaker' &&
        (model.outputModalities ?? []).includes('text') &&
        !(model.inputModalities ?? []).some((m) => m === 'audio' || m === 'speech')
    ) {
        return 'text_generation';
    }
    // Hugging Face speech-to-text runs on the transcription processor: fal is queued under the router with a durable handle, so the
    // job needs the submit-then-poll processor, not the one-shot invoke processor.
    if (requested === 'chat' && mode === 'audio-transcribe' && providerId === 'huggingface') {
        return 'audio_transcription';
    }
    // A queued TwelveLabs Pegasus analysis is a provider-side task (segmentation
    // exists ONLY as a task), so it needs the submit-then-poll processor rather
    // than the one-shot invoke processor, which would hold a worker open on it.
    if (requested === 'chat' && mode === 'video-analyze' && providerId === 'twelvelabs') {
        return 'video_analysis';
    }
    // Pegasus on Amazon Bedrock has no task — one call runs for the whole analysis —
    // but it shares the video-analysis processor so the worker hands it its deadline
    // and throttling re-drives without re-running a call that already started. Any
    // mode: the execution path routes a Bedrock Pegasus to video analysis regardless.
    if (requested === 'chat' && model && isBedrockPegasus({ providerId, ...model })) {
        return 'video_analysis';
    }
    return requested;
}

export async function enqueueJob(args: EnqueueJobArgs): Promise<EnqueueJobResult> {
    const { ctx } = args;

    // The per-run generation cap counts a pipeline's audio and video jobs by run.
    // A counted call that names no run is refused before anything is read or written.
    const counted = isCountedCall(args);
    // A run started by another run counts against the root run; a top-level run is its own root.
    const runId = args.callerContext?.rootExecutionId || args.callerContext?.executionId;
    if (counted && !runId) {
        throw new RunIdRequiredError();
    }
    // A counted call from a signed pipeline-node caller may only name its own pipeline.
    // Uncounted jobs (video analysis, async image generation, upscale) are not bound, so a
    // node that calls them without a caller context keeps working. Known limit: the
    // execution id itself is not signed, so a node could still send a fresh one.
    if (
        counted &&
        isSignedPipelineNode(args.principal) &&
        (!args.principal?.pipelineId || args.callerContext?.pipelineId !== args.principal.pipelineId)
    ) {
        throw new PipelineMismatchError();
    }
    const modelRef = coerceModelReference(args.model);
    const refLabel = modelReferenceLabel(modelRef);

    // Validate BEFORE queueing, so a request that cannot possibly succeed is
    // rejected synchronously with a 4xx the caller can act on. Without this the
    // caller gets a 202 and discovers the problem minutes later by polling — and
    // a pipeline would have to wait out its task timeout to find out.
    //
    // The worker resolves again at execution. That is not redundant: a model can
    // be withdrawn, or a policy changed, between submission and execution, and it
    // is the state at execution that decides whether the call may proceed.
    const resolvedModel = await resolveModelReference(modelRef, ctx);

    if (resolvedModel.status === 'removed') {
        throw new ModelRemovedError(refLabel);
    }

    // Listed by the provider but only reachable over a surface this service does not
    // speak. Refused before any provider call, with the catalog's reason, rather
    // than as a provider 400 about request shape.
    if (resolvedModel.unsupportedReason) {
        throw new ModelNotInvocableError(refLabel, resolvedModel.unsupportedReason);
    }

    // Media Lake can call it, but the provider has not entitled this account to it
    // (AudioShake answers `requestAccess` for its gated models). Refused here, before
    // a job exists, with its own code: the fix is in the provider's console, and a
    // queued attempt would only fail at the provider once the job had started.
    if (resolvedModel.access === 'request_access') {
        throw new ModelAccessRequiredError(refLabel, resolvedModel.providerId);
    }

    const policy = await getModelPolicy(ctx.tenantId);
    validateModelPolicy(policy, resolvedModel);

    // Refuse a capability the model lacks before a job exists, from the resolved
    // model's declared `speech` descriptor — the async twin of the sync check in
    // `execute-invocation.ts`, so a queued `audio-transcribe` with `diarize: true`
    // against a non-diarizing model is a typed 422 now, not a job that runs and
    // returns a transcript with every speaker null. A no-op for every model with no
    // `speech` descriptor.
    // `/segment` needs a model that declares segmentation (Segment Anything on sam-async),
    // and a prompt that model takes:
    // refused before a job exists, as the sync routes refuse a capability.
    if (
        args.invocationType === 'image_segmentation' &&
        !(resolvedModel.capabilities ?? []).includes('segment')
    ) {
        throw new CapabilityNotDeclaredError(
            `Model '${refLabel}' does not declare the 'segment' capability: it does not segment images.`,
        );
    }
    if (args.invocationType === 'image_segmentation') {
        try {
            checkSegmentPrompt(
                args.requestPayload as StoredSegmentRequest,
                resolvedModel.segmentation?.prompts ?? [],
            );
        } catch (error) {
            if (error instanceof SegmentContractError) {
                throw new InvocationInputError(`Model '${refLabel}': ${error.message}`);
            }
            throw error;
        }
    }
    // `/upscale` needs a model that declares the `upscale` capability and the request's task
    // among its own; the request is validated against the container's contract here, so a bad
    // option is a typed 422 before a job exists and not a failed job later.
    if (args.invocationType === 'media_upscale') {
        if (!(resolvedModel.capabilities ?? []).includes('upscale')) {
            throw new CapabilityNotDeclaredError(
                `Model '${refLabel}' does not declare the 'upscale' capability: it does not enlarge video or images.`,
            );
        }
        const upscaleRequest = args.requestPayload as unknown as StoredUpscaleRequest;
        try {
            upscaleSource(upscaleRequest);
            buildSeedvrRequest({
                tenantId: ctx.tenantId,
                jobId: 'check',
                request: upscaleRequest,
                sourceUri: 's3://check/source',
                resultPrefix: 's3://check/results/',
            });
        } catch (error) {
            if (error instanceof SeedvrContractError) {
                throw new InvocationInputError(`Model '${refLabel}': ${error.message}`);
            }
            throw error;
        }
        const declared = resolvedModel.upscale;
        if (declared && !declared.tasks.includes(upscaleRequest.task)) {
            throw new InvocationInputError(
                `Model '${refLabel}' does not serve '${upscaleRequest.task}' (it serves ${declared.tasks.join(', ')}).`,
            );
        }
        const factor = upscaleRequest.options?.scale;
        if (declared && typeof factor === 'number' && factor > declared.maxScale) {
            throw new InvocationInputError(
                `Model '${refLabel}': options.scale ${factor} is above the model's limit of ${declared.maxScale}.`,
            );
        }
    }
    if (requestModeOf(args.requestPayload) === 'audio-transcribe') {
        assertSpeechCapability(resolvedModel, {
            diarize: requestDiarizeOf(args.requestPayload),
        });
    }

    // An AudioShake job can reach models the reference does not name: a separation
    // runs every requested stem as a target of one task, and each target is its own
    // catalog row. Each is refused here, before a job exists, as the referenced model
    // was just above, and the job stores the checked list so the worker submits
    // exactly that. See `audioshake-targets.ts`.
    const checkedPayload =
        resolvedModel.providerId === 'audioshake'
            ? await prepareAudioShakeRequest({
                  ctx,
                  model: resolvedModel,
                  modelLabel: refLabel,
                  policy,
                  requestPayload: args.requestPayload,
              })
            : args.requestPayload;

    // Which queued transcription this is can only be known now, after resolution.
    //
    // `mode: 'audio-transcribe'` covers two transports that share nothing: Amazon
    // Transcribe is submit-then-poll and is served by the batch processor, while
    // fal, Meta and the internal transports answer inside the worker through the
    // ordinary invocation pipeline. The route cannot tell them apart — it has only
    // the model REFERENCE, which may be an alias — so the refinement belongs here,
    // where the provider is resolved and before the deadline is derived from it.
    const invocationType = effectiveInvocationType(
        args.invocationType,
        requestModeOf(args.requestPayload),
        resolvedModel.providerId,
        resolvedModel,
    );

    // Pin the prompt version.
    //
    // A reference by alias ('live') resolves to whatever is published at compile
    // time. The route compiles now to validate; the worker compiles again minutes
    // later. If the prompt is republished in between, the worker executes a
    // version nothing ever checked and the recorded attribution is for a version
    // that was never run. Resolving to a concrete version here removes the window.
    let requestPayload = checkedPayload;
    // An inline prompt has no version to pin; a draft compile is already the
    // draft, re-read on purpose at run time (a test run).
    if (args.prompt?.promptRef && !args.prompt.promptRef.draft) {
        const compiled = await resolvePrompt(args.prompt as never, ctx);
        requestPayload = pinPromptInto(requestPayload, {
            ...args.prompt,
            promptRef: {
                promptId: args.prompt.promptRef.promptId,
                // At most one of range, label and version is allowed, so the
                // label or range must be dropped rather than sent alongside the pin.
                version: String(compiled.version),
            },
        });
    } else if (args.prompt) {
        await resolvePrompt(args.prompt as never, ctx);
    }

    const aliasId = resolvedModel.source?.kind === 'alias' ? resolvedModel.source.aliasId : null;
    const routeIndex =
        resolvedModel.source?.kind === 'alias' ? resolvedModel.source.routeIndex : null;

    const key = args.idempotencyKey ?? null;
    const jobId = key ? jobIdForKey(ctx.tenantId, key) : crypto.randomUUID();
    const now = new Date().toISOString();
    // Queue time is not run time: the run bound only starts once a worker picks the
    // job up (the worker re-derives it then), so the submission deadline adds the
    // queue allowance in front of it. `args.deadlineMs` overrides the RUN bound only.
    const deadlineAt = new Date(
        Date.now() +
            queueAllowanceMs() +
            (args.deadlineMs ?? deadlineMsFor(invocationType, resolvedModel.providerId)),
    ).toISOString();
    const statusUrl = `/v1/models/jobs/${jobId}`;

    const deduplicatedResult = (existing: Awaited<ReturnType<typeof getJob>>): EnqueueJobResult => {
        logger.info('Idempotent submission matched an existing job', {
            jobId,
            status: existing?.status,
        });
        // The REAL status, not `queued`. Measured on a test deployment: a Step Functions retry of
        // a MOSS window whose job had failed (JOB_TIMEOUT) presented the same key,
        // was told `queued`, parked on the dead job and waited out its 3-hour task
        // timeout. The submitter resubmits under a fresh key when it sees `failed`.
        const status: JobStatus = existing?.status ?? 'queued';
        const failure = status === 'failed' ? existingError(existing?.result) : undefined;
        return {
            jobId,
            status,
            ...(failure ? { error: failure } : {}),
            statusUrl,
            estimatedCompletionSeconds: args.estimatedCompletionSeconds,
            deduplicated: true,
            provider: {
                id: resolvedModel.providerId,
                modelId: resolvedModel.providerModelId,
                region: resolvedModel.region,
            },
        };
    };

    // Take the run's slot last, after every check that can refuse the request, so
    // only a job about to be written spends one. Every branch below that writes no
    // new job gives it back: a replay by key never counts.
    const slotRun = counted ? (runId as string) : null;
    const giveSlotBack = async () => {
        if (slotRun) await releaseGenerationSlot(ctx.tenantId, slotRun);
    };
    if (slotRun) {
        const limit = await getMaxGenerationsPerRun(ctx.tenantId);
        try {
            await takeGenerationSlot(ctx.tenantId, slotRun, limit);
        } catch (error) {
            // A retry of a step whose job already exists is a replay, not a new
            // generation: it gets its job back even when the run is at its limit.
            if (error instanceof RunGenerationLimitError && key) {
                const existing = await getJob(ctx.tenantId, jobId);
                if (existing) return deduplicatedResult(existing);
            }
            throw error;
        }
    }

    try {
        await createJob(
            {
                tenantId: ctx.tenantId,
                jobId,
                userId: args.userId,
                logicalModelId: resolvedModel.modelId,
                aliasId,
                routeIndex,
                provider: resolvedModel.providerId,
                providerModelId: resolvedModel.providerModelId,
                invocationType,
                // Carried on the RECORD because that is what the worker reads; the
                // queue message is only a pointer. The submitting request's header is
                // long gone by the time the job runs.
                ...(args.sourceService ? { sourceService: args.sourceService } : {}),
                ...(args.callerContext ? { callerContext: args.callerContext } : {}),
                status: 'queued',
                requestPayload,
                result: null,
                mediaOutputs: null,
                timing: { queuedAt: now, startedAt: null, completedAt: null },
                processingDeadline: null,
                deadlineAt,
                cost: null,
                idempotencyKey: key,
                pollGeneration: 0,
            },
            // Only conditional when the id came from a key. An unkeyed job gets a
            // fresh uuid, where a collision would be a bug rather than a duplicate.
            { failIfExists: key !== null },
        );
    } catch (error) {
        // No new job was written, so the slot is given back.
        await giveSlotBack();
        if (error instanceof JobAlreadyExistsError) {
            // The caller is retrying something already in flight or finished. Hand
            // back the same job instead of starting a second billed invocation.
            return deduplicatedResult(await getJob(ctx.tenantId, jobId));
        }
        throw error;
    }

    // The row now exists and says `queued`, so a failure to enqueue must NOT be
    // reported as a queued job: nothing would ever process it and a client
    // polling statusUrl would wait on `queued` forever. Mark it failed and say so
    // synchronously.
    try {
        await submitJob({
            jobId,
            tenantId: ctx.tenantId,
            userId: args.userId,
            logicalModelId: resolvedModel.modelId,
            aliasId,
            routeIndex,
            provider: resolvedModel.providerId,
            providerModelId: resolvedModel.providerModelId,
            region: resolvedModel.region,
            invocationType,
            ...(args.sourceService ? { sourceService: args.sourceService } : {}),
            ...(args.callerContext ? { callerContext: args.callerContext } : {}),
            // No requestPayload: the message is a pointer and the worker reads the
            // request off the record. See infra/sqs-client.ts.
        });
    } catch (enqueueError) {
        const message =
            enqueueError instanceof Error ? enqueueError.message : String(enqueueError);
        logger.error('Failed to enqueue job', { jobId, error: message });

        // try/catch rather than `.catch()`: this block exists so a secondary
        // failure cannot mask the primary one, and a `.catch()` on anything that
        // is not a promise throws a TypeError which would do exactly that —
        // surfacing a retryable 503 as an internal error instead.
        try {
            await markFailed(ctx.tenantId, jobId, {
                code: 'JOB_ENQUEUE_FAILED',
                message,
            });
            // The job is failed, so nothing will run it and it does not count against
            // the run. If markFailed fails the slot stays spent: the send may have
            // reached SQS and the worker may still run the queued job.
            await giveSlotBack();
        } catch (updateError) {
            logger.error('Failed to mark job failed', { jobId, error: String(updateError) });
        }

        throw new JobEnqueueFailedError(jobId);
    }

    logger.info('Job queued', { jobId, invocationType, modelId: resolvedModel.modelId });

    return {
        jobId,
        status: 'queued',
        statusUrl,
        estimatedCompletionSeconds: args.estimatedCompletionSeconds,
        deduplicated: false,
        provider: {
            id: resolvedModel.providerId,
            modelId: resolvedModel.providerModelId,
            region: resolvedModel.region,
        },
    };
}

/** `{code, message}` from a failed job's stored result, or undefined when it has none. */
function existingError(result: unknown): { code: string; message: string } | undefined {
    const error = (result as { error?: { code?: unknown; message?: unknown } } | null)?.error;
    if (!error || typeof error !== 'object') return undefined;
    return {
        code: typeof error.code === 'string' ? error.code : 'JOB_FAILED',
        message: typeof error.message === 'string' ? error.message : '',
    };
}
