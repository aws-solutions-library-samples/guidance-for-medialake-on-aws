import type { ProviderMetadata } from 'ai';
/**
 * The model invocation pipeline, independent of how it was triggered.
 *
 * Flow:
 *   resolve target → check status → check policy → compile prompt →
 *   resolve credentials → APPLY GATES → translate IR → invoke → enforce output
 *   contract → calculate cost → write record → publish ModelInvoked
 *
 * This is called from TWO places and must behave identically in both: the
 * synchronous `POST /invoke` route, and the async job worker's invoke processor.
 * That is the whole reason it is not in the route any more. API Gateway
 * terminates a connection at 29 seconds, so a model that is synchronous but slow
 * can only be served by running this same pipeline somewhere without an HTTP
 * connection attached to it — and running a *second*, divergent copy of it there
 * is how the two paths would silently drift on cost, attribution and enforcement.
 *
 * The gate/translate steps sit between prompt compilation and transport
 * deliberately: a prompt that a destination cannot honour must fail before any
 * provider is charged, and the IR must be translated to that destination's wire
 * shape rather than flattened to a string.
 *
 * This module raises typed errors and NEVER builds an HTTP response. Rendering
 * belongs to the caller: the route turns an error into a status code, the worker
 * turns the same error into a job record and an event. `error-outcome.ts` is the
 * one place that maps them, so the two cannot disagree.
 *
 * Publishing `ModelInvocationFailed` is likewise the caller's job — the worker
 * must pair it with `ModelJobCompleted`, and doing it here would double-publish.
 * Success recording (`writeInvocationRecord` + `ModelInvoked`) IS done here,
 * because it is part of the invocation itself and both callers want it identical.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { generateText, jsonSchema, type ModelMessage, type ToolSet } from 'ai';
import {
    coerceModelReference,
    modelReferenceLabel,
    resolveModelReference,
} from '../domain/catalog-resolver.js';
import { calculateCost } from '../domain/cost-calculator.js';
import {
    applyGates,
    buildDestinationProfile,
    type GateOutcome,
} from '../domain/destination-profile.js';
import {
    EVENT_SOURCE,
    SCHEMA_VERSION,
    type CallerAttribution,
    type InvocationType,
} from '../domain/events.js';
import {
    fetchableMediaUrl,
    flattenIrToPrompt,
    pegasusInlineToken,
    mimeTypeForUrl,
    resolveIrMedia,
    translateIrToCoreMessages,
    type ResolvedIr,
    type ResolvedMediaPart,
} from '../domain/ir-translator.js';
import type {
    Message,
    RequestContext as DomainRequestContext,
    UsageQuantities,
    UsageUnit,
} from '../domain/models.js';
import { needsNoStoredCredential } from '../domain/models.js';
import {
    defaultAcceptsFor,
    toPegasusDefinitions,
    type CompileResult,
    type IrMediaPart,
    type PegasusSegmentDefinition,
    isTextPart,
    type IrPart,
} from '../domain/prompt-ir.js';
import { mergeSettings } from '../domain/prompt-fit.js';
import { resolveLibraryResource } from './library-resources.js';
import {
    snapshotCompiledPrompt,
    type CompiledPromptSnapshot,
} from '../domain/prompt-snapshot.js';
import { ForbiddenError, validateModelPolicy } from '../domain/policy-checker.js';
import { permissionGranted } from '../domain/authorization.js';
import { offloadIfOversized } from './payload-offload.js';
import { getModelPolicy, getProvider } from '../infra/catalog-repository.js';
import { buildSchemaInstruction, executeWithContract } from '../infra/contract-executor.js';
import { publishEvent } from '../infra/event-publisher.js';
import { resolveProviderCredentials } from '../infra/integration-client.js';
import { processFalImageEdit } from '../infra/fal-media-adapter.js';
import { safeAiSdkDownload } from '../infra/ai-sdk-download.js';
import { writeInvocationRecord } from '../infra/invocation-repository.js';
import { toErrorOutcome } from './error-outcome.js';
import type { ProviderInvocationHandle } from '../infra/invocation-repository.js';
import {
    analysisModeOf,
    transcriptSegmentsOf,
    getPegasusTask,
    invokePegasus,
    PegasusError,
    submitPegasusTask,
    type PegasusMediaSource,
    type PegasusRequest,
    type PegasusResult,
} from '../infra/pegasus-adapter.js';
import {
    BEDROCK_PEGASUS_MAX_SECONDS,
    invokeBedrockPegasus,
    type BedrockPegasusResult,
} from '../infra/bedrock-pegasus-adapter.js';
import { isBedrockPegasus } from '../domain/bedrock-families.js';
import {
    toAiSdkModel,
    toBedrockInvocationId,
    withCallerSampling,
} from '../infra/provider-adapters.js';
import { derivedGeoPrefix } from '../domain/inference-profile.js';
import { megapixelsOfSize, outputUnitFor, pricedAmong } from '../domain/cost-units.js';
import { resolvePrompt } from '../infra/prompt-resolver.js';
import { generationSnapshot, type GenerationSnapshot } from '../domain/provenance.js';
import { resolveAssetUrl } from '../infra/asset-resolver.js';
import { transcribe } from '../infra/transcription-adapters.js';
import { AWS_TRANSCRIBE_PROVIDER_ID } from '../infra/transcribe-jobs.js';
import type { InvokeRequest } from '../api/models.js';
import {
    CapabilityNotDeclaredError,
    InvocationInputError,
    MissingCredentialsError,
    ModelAccessRequiredError,
    ModelRemovedError,
    ModelNotInvocableError,
    assertSpeechCapability,
} from './errors.js';
import { providerTokenCounts } from '../infra/ai-usage.js';

const logger = new Logger({ serviceName: 'models-invoke' });

/** Prompt attribution carried onto the record and the event. */
interface PromptAttribution {
    promptId?: string;
    /** The semantic version compiled; `null` for a draft run. */
    promptVersion?: string | null;
    promptLabel?: string | null;
    promptRange?: string | null;
    /** Display name and slug at compile time — snapshotted onto the generation block. */
    promptName?: string;
    promptSlug?: string;
    enforcementApplied?: string;
    passCount?: number;
    /**
     * What was actually sent to the provider, for the reader who asks "which
     * prompt produced this value?" and means the text, not the id. Recompiling the
     * version later cannot answer that: a label moves and variables are filled from
     * the asset at run time. Credential-stripped — see `snapshotCompiledPrompt`.
     */
    compiledPrompt?: CompiledPromptSnapshot;
    /** The variable values the run used — asset references, never bytes. */
    promptVariables?: Record<string, unknown>;
    /** `sha256:` digest of the compiled content; the draft digest for a test run. */
    contentDigest?: string;
    /** Why the model ran. */
    executionSource?: string;
    /** Adaptations the fit check made for this model. */
    adaptations?: { kind: string; message: string; field?: string }[];
    /** Neutral settings the model does not take and were dropped. */
    droppedSettings?: string[];
    /** `false` when the caller turned the provider's safety checker off. */
    safetyChecker?: boolean;
    /** `s3://bucket/key` of the offloaded snapshot and variables. */
    payloadRef?: string;
    /** The snapshot did not fit and no payload bucket was configured. */
    payloadTruncated?: boolean;
}

/**
 * Resolve the IR's media parts to provider-fetchable URLs.
 *
 * An asset reference is resolved through the Assets service with the representation
 * its purpose asks for unless the part names `accepts`; a URL passes through;
 * a reference-library part has no URL here (the generation translator maps it).
 */
async function resolveCompiledMedia(compiled: CompileResult, tenantId: string): Promise<ResolvedIr> {
    return resolveIrMedia(compiled.ir, async (part: IrMediaPart) => {
        if (part.ref?.kind === 'url' && part.ref.url) return part.ref.url;
        if (part.ref?.kind === 'asset' && part.ref.assetId) {
            const accepts = part.ref.accepts ?? defaultAcceptsFor(part.purpose);
            return resolveAssetUrl({
                assetId: part.ref.assetId,
                mediaType: part.type === 'file' ? 'document' : part.type,
                accepts: accepts === 'original' ? ['source/original'] : undefined,
                tenantId,
            });
        }
        return null;
    });
}

/**
 * Fill each `library` media part's `resourceId` from the prepared resource for this
 * provider, on both the compiled IR and its resolved copy (the translators read the
 * resolved one), and name what is missing. A library whose provider holds no resource
 * kind (a voice library on a chat model) resolves to nothing and is not missing: its
 * samples are the media.
 */
async function resolveLibraryParts(
    irs: { messages: { parts: (IrPart | ResolvedMediaPart)[] }[] }[],
    providerId: string,
    ctx: Pick<DomainRequestContext, 'tenantId' | 'onBehalfOf'>,
): Promise<{ missing: string[] }> {
    const missing = new Set<string>();
    const resolvedIds = new Map<string, string>();
    for (const ir of irs) {
        for (const message of ir.messages) {
            for (const part of message.parts) {
                if (isTextPart(part) || !part.library || part.resourceId) continue;
                const collectionId = part.library.collectionId;
                let resourceId = resolvedIds.get(collectionId);
                if (resourceId === undefined) {
                    const resolved = await resolveLibraryResource({ collectionId, providerId, ctx });
                    if ('resourceId' in resolved) {
                        resourceId = resolved.resourceId;
                        resolvedIds.set(collectionId, resourceId);
                    } else {
                        if (resolved.missing) missing.add(resolved.missing);
                        resolvedIds.set(collectionId, '');
                        resourceId = '';
                    }
                }
                if (resourceId) part.resourceId = resourceId;
            }
        }
    }
    return { missing: [...missing] };
}

/** What the caller must supply to run an invocation. */
export interface ExecuteInvocationArgs {
    /** An already-validated request. Validation is a transport concern. */
    request: InvokeRequest;
    ctx: DomainRequestContext;
    /** Who is calling, and on behalf of which of their entities. */
    caller: CallerAttribution;
    /** Correlates the response, the invocation record and the event. */
    invocationId: string;
    /**
     * Recorded on the invocation record so usage can be split by how the call
     * was made. `'async'` when the async job worker is running this.
     */
    mode: 'sync' | 'async';
    /**
     * When the caller started timing. Supplied by the worker so `latencyMs`
     * measures provider time rather than time since the worker woke up.
     */
    startTime?: number;
    /**
     * Abandons the provider call. Supplied by the async job worker so a slow call fails
     * the job as MODEL_TIMEOUT before Lambda kills the worker mid-call.
     */
    abortSignal?: AbortSignal;
    /**
     * Supplied only by the async `video_analysis` processor.
     *
     * TwelveLabs serves segmentation as a provider-side task that outlives any
     * one worker invocation. With this set, the video-analysis step submits the
     * task on the first pickup (or polls the one already recorded in `handles`)
     * and throws {@link ProviderTaskPendingSignal} while it runs, so the
     * processor can re-drive instead of holding a Lambda open. Everything before
     * that step — resolution, policy, prompt compilation, the gates, credentials —
     * runs identically on every pickup, which is what keeps this ONE invocation
     * pipeline rather than a second Pegasus path with its own enforcement.
     */
    providerTask?: {
        handles: readonly ProviderInvocationHandle[];
        /** Stable per job, so a redelivered submit does not start a second task. */
        idempotencyKey: string;
    };
    /**
     * Epoch milliseconds by which a single provider call must have been abandoned.
     *
     * Supplied by the async worker from its Lambda's remaining time. A Pegasus call on
     * Amazon Bedrock has no task to come back to — one connection runs for the whole
     * analysis — so it is aborted against this rather than left to be killed with the
     * Lambda, which would record no verdict and leave the message to be redelivered
     * and billed again. Absent on the synchronous path, where the API Gateway budget
     * applies.
     */
    deadlineAt?: number;
}

/**
 * Thrown by the video-analysis step when a provider task is still running.
 *
 * Control flow, not failure: nothing is recorded or published, because the
 * invocation has not finished. The `video_analysis` processor catches it,
 * persists `handles`, and re-drives the job.
 */
export class ProviderTaskPendingSignal extends Error {
    readonly handles: ProviderInvocationHandle[];

    constructor(handles: ProviderInvocationHandle[]) {
        super('Provider task still running');
        this.name = 'ProviderTaskPendingSignal';
        this.handles = handles;
    }
}

/** A completed invocation, in terms both transports can use. */
export interface InvocationSuccess {
    invocationId: string;
    invocationType: InvocationType;
    /**
     * The response body the synchronous route returns verbatim, and the payload
     * the worker persists on the job record.
     */
    response: Record<string, unknown>;
    usage: UsageQuantities;
    cost: ReturnType<typeof calculateCost>;
    latencyMs: number;
    resolvedModel: {
        modelId: string;
        providerId: string;
        providerModelId: string;
        region: string;
    };
    aliasId: string | null;
    routeIndex: number | null;
}

/**
 * Describe a model reference without resolving it.
 *
 * Both callers need these two values to publish `ModelInvocationFailed` when the
 * invocation throws BEFORE resolution completes — at which point there is no
 * resolved model to name, and the reference as supplied is all that is known.
 */
export function describeModelReference(model: InvokeRequest['model']): {
    refLabel: string;
    reqAliasId: string | null;
} {
    const modelRef = coerceModelReference(model);
    const refLabel = modelReferenceLabel(modelRef);
    const reqAliasId =
        typeof modelRef === 'string'
            ? modelRef.includes('/')
                ? null
                : modelRef
            : 'aliasId' in modelRef
              ? modelRef.aliasId
              : null;
    return { refLabel, reqAliasId };
}


/**
 * Run an invocation to completion.
 *
 * Throws on every failure — see the module docblock for why nothing here builds
 * an HTTP response. Records the invocation and publishes `ModelInvoked` on
 * success before returning.
 */
export async function executeInvocation(
    args: ExecuteInvocationArgs,
): Promise<InvocationSuccess> {
    const seen: ResolutionSeen = {};
    const startTime = args.startTime ?? Date.now();
    try {
        return await executeInvocationInner({ ...args, startTime }, seen);
    } catch (error) {
        // Only a call that reached the provider is an invocation. A refusal before
        // that (not found, policy, gate, bad input) leaves no record, as before.
        const outcome = toErrorOutcome(error);
        if (seen.resolved && outcome.providerFailure) {
            await recordInvocationFailure(args, seen.resolved, outcome, Date.now() - startTime);
        }
        throw error;
    }
}

/** What resolution produced, kept so a failure after it can be recorded against it. */
interface ResolutionSeen {
    resolved?: {
        resolvedModel: Awaited<ReturnType<typeof resolveModelReference>>;
        aliasId: string | null;
        routeIndex: number | null;
    };
}

/**
 * The invocation type a mode is recorded under — the same one each success branch
 * below writes, so a failure and a success of the same call land in the same row type.
 */
function recordedInvocationType(mode: string | undefined): InvocationType {
    switch (mode) {
        case 'audio-transcribe':
            return 'audio_transcription';
        case 'image-process':
            return 'image_process';
        case 'video-analyze':
            return 'video_analysis';
        default:
            return 'chat';
    }
}

/**
 * Write the invocation ledger row for a provider call that failed.
 *
 * Success wrote a row and failure did not, so the usage and invocation views listed
 * only successes: a pipeline step whose every model call was refused by the provider
 * (403 on every Bedrock generative model, test deployment, 2026-11-05) showed nothing failing
 * in the Models Service. Never throws: the caller is owed the original error.
 */
async function recordInvocationFailure(
    args: ExecuteInvocationArgs,
    resolved: NonNullable<ResolutionSeen['resolved']>,
    outcome: ReturnType<typeof toErrorOutcome>,
    latencyMs: number,
): Promise<void> {
    const { resolvedModel, aliasId, routeIndex } = resolved;
    try {
        await writeInvocationRecord({
            tenantId: args.ctx.tenantId,
            invocationId: args.invocationId,
            logicalModelId: resolvedModel.modelId,
            aliasId,
            routeIndex,
            provider: resolvedModel.providerId,
            providerModelId: resolvedModel.providerModelId,
            region: resolvedModel.region,
            invocationType: recordedInvocationType(args.request.mode),
            mode: args.mode,
            // Nothing was measured: the provider refused or did not answer.
            usage: {},
            cost: { totalCost: null, currency: 'USD', reason: 'USAGE_UNAVAILABLE' },
            latencyMs,
            retryCount: 0,
            routesTried: [],
            status: 'error',
            errorCode: outcome.code,
            executedAt: new Date().toISOString(),
            ...args.caller,
        });
    } catch (err) {
        logger.error('Failed to write the invocation record for a failed call', {
            invocationId: args.invocationId,
            error: String(err),
        });
    }
}

async function executeInvocationInner(
    args: ExecuteInvocationArgs,
    seen: ResolutionSeen,
): Promise<InvocationSuccess> {
    const { ctx, caller, invocationId, mode } = args;
    // `let`: the prompt's recommended settings are merged into the request.
    let request = args.request;
    const startTime = args.startTime ?? Date.now();

    const modelRef = coerceModelReference(request.model);
    const refLabel = modelReferenceLabel(modelRef);
    // Turning the provider's safety checker off is a separate capability,
    // checked here so every path (sync, queued, every mode) refuses the same way.
    const safetyOff = request.metadata?.safetyChecker === false;
    if (safetyOff && !permissionGranted(ctx.onBehalfOf?.permissions ?? [], 'models:disable_safety')) {
        throw new ForbiddenError(
            'SAFETY_CHECKER_REQUIRED',
            "Turning the safety checker off needs the 'models:disable_safety' permission.",
        );
    }

    const domainCtx: DomainRequestContext = {
        tenantId: ctx.tenantId,
        userId: ctx.userId,
        correlationId: ctx.correlationId,
        // Route conditions on `tags` match against the request's tags;
        // without them every tagged route was rejected.
        ...(request.metadata?.tags?.length ? { tags: request.metadata.tags } : {}),
        ...(ctx.onBehalfOf ? { onBehalfOf: ctx.onBehalfOf } : {}),
        ...(ctx.executionSource ? { executionSource: ctx.executionSource } : {}),
    };

    {
        // Resolve target (alias passthrough/routing or direct provider model)
        const resolvedModel = await resolveModelReference(modelRef, domainCtx);
        const aliasId = resolvedModel.source?.kind === 'alias' ? resolvedModel.source.aliasId : null;
        const routeIndex =
            resolvedModel.source?.kind === 'alias' ? resolvedModel.source.routeIndex : null;
        seen.resolved = { resolvedModel, aliasId, routeIndex };

        // Check model status
        if (resolvedModel.status === 'removed') {
            throw new ModelRemovedError(refLabel);
        }

        // Listed by the provider but only reachable over a surface this service does not
        // speak. Refused before any provider call, with the catalog's reason, rather
        // than as a provider 400 about request shape.
        if (resolvedModel.unsupportedReason) {
            throw new ModelNotInvocableError(refLabel, resolvedModel.unsupportedReason);
        }

        // Callable, but not entitled for this provider account. Refused before any
        // provider call with its own code, because the admin's fix is in the
        // provider's console rather than a Media Lake release.
        if (resolvedModel.access === 'request_access') {
            throw new ModelAccessRequiredError(refLabel, resolvedModel.providerId);
        }

        if (resolvedModel.status === 'deprecated') {
            logger.warn('Invoking deprecated model', {
                modelId: resolvedModel.modelId,
                deprecation: resolvedModel.deprecation,
            });
        }

        // Authorize the invocation against the RESOLVED provider model.
        // This applies uniformly to alias, passthrough, and direct references
        // (all resolve to a concrete ${providerId}/${providerModelId}), so the
        // tenant allow/block policy governs every invocation path identically.
        // (Caller-scope `models:invoke` is registered in the permission registry
        // for permission-set gating; the API Gateway authorizer authenticates the
        // caller and service/IAM callers are authorized via execute-api.)
        const policy = await getModelPolicy(ctx.tenantId);
        validateModelPolicy(policy, resolvedModel);

        // Compile the prompt into its IR, if one was referenced.
        //
        // The WHOLE compile result is kept, not just its messages: the gates and the
        // fit check run on `needs`, `output` and `settings`, the translator on `ir`,
        // and the Pegasus path on `segmentation`. Media parts are resolved to URLs
        // HERE, inside executeInvocation, so a queued job mints them at dequeue.
        let compiled: CompileResult | null = null;
        let resolvedIr: ResolvedIr | null = null;
        let pegasusDefinitions: PegasusSegmentDefinition[] | undefined;
        let promptAttribution: PromptAttribution = safetyOff ? { safetyChecker: false } : {};
        if (request.prompt?.type === 'prompt_service') {
            compiled = await resolvePrompt(request.prompt, {
                tenantId: ctx.tenantId,
                onBehalfOf: ctx.onBehalfOf,
            });
            resolvedIr = await resolveCompiledMedia(compiled, ctx.tenantId);
            pegasusDefinitions =
                compiled.segmentation && compiled.segmentation.timeSource === 'video_model'
                    ? toPegasusDefinitions(compiled.segmentation)
                    : undefined;
            promptAttribution = {
                ...promptAttribution,
                promptId: compiled.promptId,
                promptVersion: compiled.version,
                promptLabel: compiled.label ?? null,
                promptRange: compiled.range ?? null,
                promptName: compiled.name,
                promptSlug: compiled.slug,
                // The rendered prompt itself, so the value this invocation writes can
                // be traced back to the text that asked for it. Under segmentation the
                // definitions are the request, so the snapshot records those too.
                compiledPrompt: snapshotCompiledPrompt(resolvedIr, compiled.estimatedTokens, pegasusDefinitions),
                promptVariables: request.prompt.variables ?? {},
                contentDigest: compiled.contentDigest,
                executionSource: ctx.executionSource ?? (compiled.draft ? 'test' : undefined),
            };
        }

        // Async-only modes, refused before anything else is resolved.
        //
        // Ordering is load-bearing. This used to sit at step 6b, after credential
        // resolution, so the caller never saw it: `internal` is not in the
        // IAM-auth provider set, so resolution threw first and the response read
        // "Provider 'internal' has no credentialRef configured" — a message about a
        // missing secret, for a transport that signs with SigV4 and for a request
        // whose real problem is that it can never be answered inline at all.
        //
        // Async-only for the same reason `aws-transcribe` is: source separation is
        // minutes of GPU wall clock, so a synchronous answer is impossible rather
        // than merely slow, and API Gateway's 29-second ceiling would cut the
        // connection with nothing to read.
        if (request.mode === 'audio-separate' || request.mode === 'audio-structure') {
            throw new InvocationInputError(
                `mode '${request.mode}' is served by an asynchronous SageMaker ` +
                    'endpoint and cannot be invoked inline. Resubmit with ' +
                    '?async=true (or "async": true) and collect the result from the ' +
                    'job, which a wait-for-async-job node does for you.',
            );
        }

        // The AudioShake analysis modes, refused here for the reason `audio-separate`
        // is: each is a task on AudioShake's platform, submitted and then polled, so
        // there is no answer to wait for inline. Its own message because the pair
        // above names a SageMaker endpoint, which is not what serves these.
        if (
            request.mode === 'audio-diarize' ||
            request.mode === 'audio-detect-music' ||
            request.mode === 'audio-identify-music' ||
            // An AudioShake lyric model is the same kind of task. Checked before the two
            // refusals below, which would otherwise answer for these modes with a
            // message about an internal function or a batch-transcription input.
            (resolvedModel.providerId === 'audioshake' &&
                (request.mode === 'audio-transcribe' || request.mode === 'audio-align'))
        ) {
            throw new InvocationInputError(
                `mode '${request.mode}' runs as an AudioShake task, submitted and then ` +
                    'polled, and cannot be invoked inline. Resubmit with ?async=true (or ' +
                    '"async": true) and collect the result from the job, which a ' +
                    'wait-for-async-job node does for you.',
            );
        }

        // The internal-Lambda ONNX inference modes, refused inline for a DIFFERENT
        // reason than the two above and worth stating so nobody "optimises" it away.
        //
        // These are not slow: measured on the pinned graph, 360 seconds of audio is
        // ~1.7 seconds of segmentation. What they cannot fit is the PATH. A pipeline node
        // reaches this service through API Gateway, whose 29-second integration timeout
        // is a hard service limit, and a request carries a cold start plus a model
        // download (427 MB for the sentence splitter) plus inference over a chunk whose
        // size the pipeline chooses — m2cv6's own fixed_chunk_size_secs is 720.
        //
        // Serving them inline would therefore make the legal chunk size a function of a
        // gateway timeout, which is how a working pipeline silently becomes a failing one
        // the first time someone raises a chunk size. Async has no such coupling: the
        // bound is the worker's fifteen minutes, and the node's contract is identical
        // either way because it reads the same run-length-encoded counts.
        if (
            request.mode === 'audio-segment' ||
            request.mode === 'audio-embed' ||
            request.mode === 'text-segment' ||
            request.mode === 'audio-align'
        ) {
            throw new InvocationInputError(
                `mode '${request.mode}' is served by an internal inference function and ` +
                    'is async-only: a cold start plus a model download plus a ' +
                    'caller-sized chunk does not reliably fit API Gateway\'s 29-second ' +
                    'ceiling. Resubmit with ?async=true (or "async": true) and collect ' +
                    'the result from the job, which a wait-for-async-job node does for ' +
                    'you.',
            );
        }

        // Batch transcription is refused here for the same reason, one step earlier
        // than the adapter would.
        //
        // `aws-transcribe` authenticates with IAM, so credential resolution does not
        // reject it, and the audio check below wants `audioUrl` — which a batch caller
        // does not send, because Transcribe reads the S3 object itself. Left to fall
        // through, the caller's answer was "requires input.audioUrl": a complaint
        // about a missing field for a request whose real problem is that this provider
        // can never answer inline at all. The adapter carries the same message for a
        // caller that reaches it another way.
        if (resolvedModel.providerId === AWS_TRANSCRIBE_PROVIDER_ID) {
            throw new InvocationInputError(
                `Provider '${AWS_TRANSCRIBE_PROVIDER_ID}' is asynchronous and cannot be ` +
                    'invoked inline. Resubmit with ?async=true (or "async": true) and ' +
                    'collect the result from GET /v1/models/jobs/{jobId}, which a ' +
                    'wait-for-async-job node does for you.',
            );
        }

        // A self-hosted LLM on SageMaker async (vllm-async) has no inline entry point:
        // the request is written to S3 and answered minutes later when the GPU has scaled from
        // zero. Refused by name here, before credential resolution and the AI SDK, which would
        // otherwise answer with a message about an unsupported transport.
        if (
            resolvedModel.providerId === 'internal' &&
            resolvedModel.transport === 'internal-sagemaker' &&
            request.mode === 'chat'
        ) {
            throw new InvocationInputError(
                `Model '${resolvedModel.providerModelId}' is a self-hosted model on an ` +
                    'asynchronous endpoint and cannot be invoked inline. Resubmit with ' +
                    '?async=true (or "async": true) and collect the result from the job, which a ' +
                    'wait-for-async-job node does for you.',
            );
        }

        // A chat request must be one the model can answer. Both used to surface as a
        // 500 from deep inside the AI SDK: an empty message list ("messages must not be
        // empty"), and a chat call to a model with no chat capability (a self-hosted vision
        // classifier, whose catalog row is image in, labels out).
        if (request.mode === 'chat') {
            if (!compiled && !(request.input?.messages?.length ?? 0)) {
                throw new InvocationInputError(
                    "mode 'chat' needs input.messages (at least one message) or a prompt reference.",
                );
            }
            const caps = resolvedModel.capabilities ?? [];
            if (caps.length > 0 && !caps.includes('chat')) {
                const hint = caps.includes('vision')
                    ? ' It classifies images or detects objects: call POST /v1/models/vision.'
                    : caps.includes('embed') || caps.includes('media-embedding')
                      ? ' It returns embeddings: call POST /v1/models/embed.'
                      : '';
                throw new CapabilityNotDeclaredError(
                    `Model '${resolvedModel.providerId}/${resolvedModel.providerModelId}' does not ` +
                        `declare the 'chat' capability (it declares ${caps.join(', ')}).${hint}`,
                );
            }
        }

        // Resolve provider credentials (key-based providers only)
        let providerCredentials = resolvedModel.credentials;
        if (!needsNoStoredCredential(resolvedModel)) {
            const provider = await getProvider(ctx.tenantId, resolvedModel.providerId);
            if (!provider?.credentialRef) {
                throw new MissingCredentialsError(resolvedModel.providerId);
            }
            const resolved = await resolveProviderCredentials(provider.credentialRef, ctx.tenantId);
            providerCredentials = resolved.credentials;
        }

        // The four gates.
        //
        // Only meaningful for a compiled prompt — an ad-hoc `input.messages` call
        // has no declared requirements to check. The profile is still built for
        // the non-prompt path because the translator and Pegasus adapter both
        // need it.
        const profile = buildDestinationProfile(resolvedModel);
        let gates: GateOutcome | null = null;
        if (compiled) {
            // Reference-library parts: a `library` part needs the
            // collection's prepared resource on THIS provider. Resolved here, after the
            // model is known, into `resourceId` on the IR; a missing or failed resource is a
            // `cannot_run` with "prepare … first", the same reason the fit check reports.
            const libraries = await resolveLibraryParts(
                resolvedIr ? [compiled.ir, resolvedIr] : [compiled.ir],
                resolvedModel.providerId,
                ctx,
            );
            gates = applyGates(compiled, resolvedModel, providerCredentials, {
                ...(libraries.missing.length ? { missingLibraryResources: libraries.missing } : {}),
            });
            promptAttribution.enforcementApplied = gates.enforcement?.mode;
            promptAttribution.passCount = compiled.needs.passCount || undefined;
            promptAttribution.adaptations = gates.fit.adaptations.map((a) => ({
                kind: a.kind,
                message: a.message,
                ...(a.field ? { field: a.field } : {}),
            }));
            promptAttribution.droppedSettings = gates.fit.droppedSettings;
            if (gates.fit.adaptations.some((a) => a.shown)) {
                logger.info('Prompt adapted to the destination', {
                    adaptations: gates.fit.adaptations.filter((a) => a.shown).map((a) => a.message),
                });
            }
            // Prompt defaults ← caller values: the caller's temperature and
            // maxTokens win; the prompt's fill in what the caller left unset.
            const merged = mergeSettings(gates.fit.settings, {
                temperature: request.input.temperature,
                maxTokens: request.input.maxTokens,
            });
            request = {
                ...request,
                input: {
                    ...request.input,
                    ...(merged.temperature !== undefined && merged.temperature !== null
                        ? { temperature: merged.temperature }
                        : {}),
                    ...(merged.maxTokens !== undefined && merged.maxTokens !== null
                        ? { maxTokens: merged.maxTokens }
                        : {}),
                },
            };
        }

        // Audio transcription short-circuit.
        //
        // This has to run BEFORE `toAiSdkModel`. Transcription has no
        // representation in the AI SDK's `LanguageModelV1` interface, and the
        // providers that do speech-to-text are not OpenAI-compatible — fal
        // authenticates with `Key` and posts a per-endpoint body — so building
        // an AI SDK model first would throw before this branch was ever reached.
        if (request.mode === 'audio-transcribe') {
            const audioUrl = request.input.audioUrl;
            // Either locator is enough. A transport that reads the object itself (the
            // internal ones, under their own execution role) needs only `audioS3Uri`,
            // and requiring `audioUrl` alongside it meant minting a presigned
            // credential nobody used — with an expiry attached to a job that may sit
            // queued. An external provider is handed the URL and still requires it,
            // which the adapter enforces per-transport.
            if (!audioUrl && !request.input.audioS3Uri) {
                throw new InvocationInputError(
                    "mode 'audio-transcribe' requires input.audioUrl or input.audioS3Uri",
                );
            }

            // Refuse a capability the resolved model does not have, from its declared
            // `speech` descriptor, before any endpoint is invoked — `diarize: true`
            // against a `diarization: 'none'` model is a typed 422 rather than a
            // transcript with every speaker null discovered afterwards.
            assertSpeechCapability(resolvedModel, {
                diarize: request.input.diarize,
                language: request.input.language,
            });

            // `TranscriptionError` is no longer caught here. It carries
            // `retryable` and `statusCode`, which is everything the mapping in
            // `error-outcome.ts` needs to reproduce the previous 503
            // PROVIDER_UNAVAILABLE / 422 TRANSCRIPTION_FAILED split — and the
            // worker needs the same distinction to decide whether the job is
            // worth retrying, which an already-rendered HTTP response could not
            // tell it.
            const transcription = await transcribe(resolvedModel, providerCredentials, {
                // Empty when the caller supplied only an S3 URI. The adapters that
                // need a fetchable URL check it themselves and name the transport in
                // the refusal, which is more useful than a generic check here could
                // be: whether a URL is required is a property of the transport, and
                // an alias does not tell the caller which one it resolved to.
                audioUrl: audioUrl ?? '',
                // Forwarded because the internal transport reads the object itself and
                // REQUIRES this; without it the adapter reports the field missing while
                // the caller is in fact sending it, and the fault looks like the
                // caller's. `regions` likewise: only a transport that can crop honours
                // it, and the internal one is the one that can — dropping it here would
                // silently transcribe whole files for a feature whose entire point is
                // to process only the music.
                audioS3Uri: request.input.audioS3Uri,
                // Narrowed to the MILLISECOND contract, because that is the only one
                // transcription understands. `regions` is shared with `audio-embed`,
                // whose utterances are seconds-based and carry `spans`; passing one of
                // those here would crop to a nonsensical window rather than fail.
                regions: request.input.regions
                    ?.filter(
                        (region): region is { startMs: number; endMs?: number } =>
                            region.startMs !== undefined,
                    )
                    .map((region) => ({ startMs: region.startMs, endMs: region.endMs })),
                language: request.input.language,
                translate: request.input.translate,
                // A SECOND instance of the same defect, found while fixing the first.
                // Both are declared on the request schema and both are honoured by the
                // fal adapter (`body.diarize` / `num_speakers`), and neither was
                // forwarded — so `diarize: true` on this route has been silently
                // dropped since diarization was added, and the adapter's "requested
                // but not delivered" warning could never fire because nothing ever
                // requested it. Wiring them makes a diarizing endpoint actually return
                // speaker labels, which is additive: `speaker` was null on every
                // segment before.
                diarize: request.input.diarize,
                maxSpeakers: request.input.maxSpeakers,
                beamSize: request.input.beamSize,
                initialPrompt: request.input.initialPrompt,
            });

            const latencyMs = Date.now() - startTime;
            // Speech-to-text is billed per SECOND OF AUDIO and consumes no tokens,
            // so the audio duration is the whole of the usage. No token fields are
            // recorded: `inputTokens: 0` reads as a measurement of nothing and let a
            // token-priced model multiply it out to exactly $0. Declaring
            // `audioSeconds` expected means a provider that stops reporting timings
            // makes the cost explicitly unknown instead of silently free.
            const usage = {
                ...(transcription.durationSeconds != null
                    ? { audioSeconds: transcription.durationSeconds }
                    : {}),
                // An in-account model is billed by compute time, not per audio second.
                ...(transcription.computeSeconds !== undefined
                    ? { computeSeconds: transcription.computeSeconds }
                    : {}),
            };
            const cost = calculateCost(resolvedModel, usage, {
                expected: resolvedModel.providerId === 'internal' ? ['computeSeconds'] : ['audioSeconds'],
            });

            const generation = generationOf(invocationId, resolvedModel, promptAttribution);
            const transcribeResponse = {
                output: {
                    text: transcription.text,
                    language: transcription.language,
                    // OTIO time ranges (start + duration), directly compatible
                    // with the Asset Service segment plane.
                    segments: transcription.segments,
                    // Spread, not always-present: only providers exposing decoder
                    // internals report this. Omitting it here was the second half of
                    // why quality never reached a caller — the adapter had to carry it
                    // AND this hand-built envelope had to forward it, and a consumer
                    // reads `output.quality`, so either omission is total.
                    ...(transcription.quality ? { quality: transcription.quality } : {}),
                    // The same two-place omission, found the same way. The runner detects
                    // the language and reports its confidence, the adapter now copies it,
                    // and it STILL read as absent at the node until this envelope forwarded
                    // it too. Present only when a detection happened: a caller-supplied
                    // language has nothing to be confident about.
                    ...(typeof transcription.languageConfidence === 'number'
                        ? { languageConfidence: transcription.languageConfidence }
                        : {}),
                    ...(transcription.languageDetection
                        ? { languageDetection: transcription.languageDetection }
                        : {}),
                    // The same omission, found live on the first real Meta diarization
                    // run: the adapter set both fields and this envelope dropped them,
                    // so `diarizationRequested`/`diarized` were absent from the response
                    // even though a speaker label was present on the segment.
                    //
                    // They exist precisely so a caller does not have to infer
                    // diarization from empty labels — whether it HAPPENS depends on the
                    // resolved model, and neither the request nor the catalog says which
                    // you got. Forwarded when the adapter reported them, absent when it
                    // did not, so a transport that cannot diarize says nothing rather
                    // than claiming `false`.
                    ...(transcription.diarizationRequested !== undefined
                        ? { diarizationRequested: transcription.diarizationRequested }
                        : {}),
                    ...(transcription.diarized !== undefined
                        ? { diarized: transcription.diarized }
                        : {}),
                },
                usage,
                cost,
                generation,
                provider: {
                    id: resolvedModel.providerId,
                    modelId: resolvedModel.providerModelId,
                    region: resolvedModel.region,
                },
                diagnostics: {
                    invocationId,
                    resolvedModelId: resolvedModel.modelId,
                    aliasId,
                    routeIndex,
                    latencyMs,
                    retryCount: 0,
                    segmentCount: transcription.segments.length,
                    audioDurationSeconds: transcription.durationSeconds,
                },
            };

            await recordInvocation({
                tenantId: ctx.tenantId,
                invocationId,
                resolvedModel,
                aliasId,
                routeIndex,
                invocationType: 'audio_transcription',
                usage,
                cost,
                latencyMs,
                prompt: promptAttribution,
                caller,
                generation,
                mode,
            });

            return {
                invocationId,
                invocationType: 'audio_transcription',
                response: transcribeResponse,
                usage,
                cost,
                latencyMs,
                resolvedModel: {
                    modelId: resolvedModel.modelId,
                    providerId: resolvedModel.providerId,
                    providerModelId: resolvedModel.providerModelId,
                    region: resolvedModel.region,
                },
                aliasId,
                routeIndex,
            };
        }

        // Video analysis (TwelveLabs Pegasus, on TwelveLabs or on Bedrock).
        //
        // Also before `toAiSdkModel`, and for the same reason as transcription:
        // Pegasus has no `LanguageModelV1` representation. This is the only
        // destination that can honour `segment_definition_array` enforcement.
        // A TwelveLabs EMBEDDING model (Marengo) is not an analysis destination;
        // it falls through to `toAiSdkModel`, which refuses it by name. A
        // Bedrock-hosted Pegasus is routed here whatever the mode, because the
        // Converse path it would otherwise take cannot carry a video.
        const isTwelveLabsGenerative =
            resolvedModel.providerId === 'twelvelabs' &&
            !(resolvedModel.outputModalities ?? []).includes('embedding');
        if (request.mode === 'video-analyze' || isTwelveLabsGenerative || isBedrockPegasus(resolvedModel)) {
            return await invokeVideoAnalysis({
                request,
                ctx,
                invocationId,
                startTime,
                resolvedModel,
                providerCredentials,
                compiled,
                resolvedIr,
                pegasusDefinitions,
                gates,
                aliasId,
                routeIndex,
                promptAttribution,
                caller,
                mode,
                providerTask: args.providerTask,
                deadlineAt: args.deadlineAt,
            });
        }

        // Build AI SDK model.
        //
        // `withCallerSampling` strips the SDK's invented `temperature: 0` when
        // the caller did not ask for one — newer Anthropic models reject the
        // parameter and every call to them failed on a value nobody set.
        const aiModel = withCallerSampling(
            toAiSdkModel(resolvedModel, providerCredentials, {
                tenantId: ctx.tenantId,
                userId: ctx.userId,
            }),
            request.input.temperature,
        );

        // Assemble the messages the destination will actually receive.
        //
        // A compiled prompt goes through IR translation, which preserves roles,
        // media parts, entity anchors, and cache boundaries. An ad-hoc request
        // keeps its own messages. `input.messages` is IGNORED when a prompt was
        // compiled: honouring both would let a caller append arbitrary text to a
        // governed prompt and bypass its slot validation entirely.
        let messages: ModelMessage[];
        if (compiled && resolvedIr) {
            const schemaInstruction =
                gates?.enforcement &&
                (gates.enforcement.mode === 'prompt_instructed' ||
                    gates.enforcement.mode === 'post_hoc_validate') &&
                compiled.output?.resolvedSchema
                    ? buildSchemaInstruction(compiled.output.resolvedSchema)
                    : undefined;
            messages = translateIrToCoreMessages(resolvedIr, profile, {
                appendSystemInstruction: schemaInstruction,
                useCacheBoundaries: gates?.fit.useCacheBoundaries ?? false,
            });
            if (request.input.messages?.length) {
                logger.warn('input.messages ignored because a prompt reference was supplied', {
                    promptId: compiled.promptId,
                });
            }
        } else {
            // Resolve `kind: "asset"` media refs to signed URLs before the
            // sync conversion below. This runs inside executeInvocation on purpose —
            // the async job worker shares this pipeline, so for a queued job the
            // URL is minted at dequeue time and cannot expire while the job waits.
            const inputMessages = await resolveAssetRefsInMessages(
                request.input.messages ?? [],
                ctx.tenantId,
            );
            // Before the provider call, not after: the catalog already knows what
            // this model accepts, and a refusal here costs nothing.
            assertModalitiesSupported(inputMessages, resolvedModel);
            messages = toCoreMessages(inputMessages);
        }

        // Tool definitions.
        //
        // Tools belong to agents and nodes, not prompts: the
        // caller supplies them whether or not a prompt was compiled.
        const tools: ToolSet | undefined = buildToolSet(request.input.tools ?? []);

        // Invoke via AI SDK generateText (or raw for image-process)
        if (request.mode === 'image-process') {
            // Raw model invocation for image-to-image transformations (background
            // removal, upscaling, style transfer). The input is passed directly to
            // the provider's own API — no AI SDK wrapping.
            //
            // input.messages[0].content should contain the raw provider payload
            // (e.g. { image: "<base64>", output_format: "png" } for Stability)
            const rawPayload = request.input.messages?.[0]?.content;

            let resultBody: Record<string, unknown>;

            if (resolvedModel.providerId === 'fal') {
                // fal reaches neither transport this service already speaks:
                // Bedrock's InvokeModel does not know it, and the OpenAI-compatible
                // adapter points at fal's LLM-only shim
                // (`fal-ai/any-llm/openai/v1`). Its media endpoints each own a schema
                // at `https://fal.run/{endpoint_id}`. Before this branch, pointing an
                // image alias at a fal model returned Bedrock's "The provided model
                // identifier is invalid" — which reads as a bad alias rather than as
                // the wrong transport.
                resultBody = await processFalImageEdit(
                    resolvedModel,
                    providerCredentials,
                    rawPayload,
                );
            } else {
                const { BedrockRuntimeClient, InvokeModelCommand } = await import(
                    '@aws-sdk/client-bedrock-runtime'
                );
                const invokeRegion = resolvedModel.region || process.env.AWS_REGION || 'us-east-1';
                const bedrockClient = new BedrockRuntimeClient({ region: invokeRegion });

                let requestBody: string;
                if (typeof rawPayload === 'string') {
                    requestBody = rawPayload;
                } else {
                    requestBody = JSON.stringify(rawPayload);
                }

                // The same routing every other Bedrock call uses: a discovered
                // profile for this Region first, then the Region-derived geography.
                // Stability image models are profile-only, but rows synced before
                // discovery may not say so; the fallback keeps them on the
                // deployment's geography (`eu.` from eu-west-1) instead of the
                // `us.` this path used to hard-code, which failed outside the US.
                let modelIdForInvoke = toBedrockInvocationId(resolvedModel);
                if (
                    modelIdForInvoke === resolvedModel.providerModelId &&
                    modelIdForInvoke.startsWith('stability.')
                ) {
                    const prefix = derivedGeoPrefix(invokeRegion);
                    if (prefix) modelIdForInvoke = `${prefix}.${modelIdForInvoke}`;
                }

                const response = await bedrockClient.send(
                    new InvokeModelCommand({
                        modelId: modelIdForInvoke,
                        body: new TextEncoder().encode(requestBody),
                        contentType: 'application/json',
                        accept: 'application/json',
                    }),
                );
                resultBody = JSON.parse(new TextDecoder().decode(response.body));
            }

            const latencyMs = Date.now() - startTime;

            // Image models bill per image — and some endpoints per megapixel of
            // output, so both are measured when the payload declares a size. This
            // recorded only `inputTokens: 0, outputTokens: 0`, which let a
            // token-priced row multiply out to exactly $0: every background removal
            // and upscale in the platform was logged as free.
            //
            // The variant carries the quality/resolution tier, because Titan Image
            // and Nova Canvas price the SAME "1 image" differently by tier — a
            // difference no quantity can express.
            const imageCount = countGeneratedImages(resultBody);
            const size = declaredImageSize(rawPayload);
            const megapixels = megapixelsOfSize(size);
            // The unit the provider BILLS on: fal states `images` for most image
            // endpoints and `generations` for others, and recording both would make
            // the model report UNPRICED_UNIT for whichever its card lacks.
            const card = resolvedModel.metadata?.pricing ?? {};
            const outputUnit = outputUnitFor(card);
            const usage = {
                [outputUnit]: imageCount,
                ...(megapixels !== null ? { megapixels: megapixels * imageCount } : {}),
            };
            // Declared from what the model BILLS on, not from what was measured: fal
            // FLUX is priced per megapixel and Titan per image, and declaring the wrong
            // one reports a priceable invocation as unknown. When the card prices none
            // of them, the default output unit is declared so the cost reads unknown —
            // which is the honest answer for an unpriced image model.
            const measuredUnits: UsageUnit[] = [outputUnit, ...(megapixels !== null ? ['megapixels' as const] : [])];
            const priced = pricedAmong(card, measuredUnits);
            const cost = calculateCost(resolvedModel, usage, {
                expected: priced.length > 0 ? priced : [outputUnit],
                ...(size ? { tier: `standard-${size}` } : {}),
            });

            const generation = generationOf(invocationId, resolvedModel, promptAttribution);
            const invokeResponse = {
                output: { raw: resultBody },
                usage,
                cost,
                generation,
                provider: {
                    id: resolvedModel.providerId,
                    modelId: resolvedModel.providerModelId,
                    region: resolvedModel.region,
                },
                diagnostics: {
                    invocationId,
                    resolvedModelId: resolvedModel.modelId,
                    aliasId,
                    routeIndex,
                    latencyMs,
                    retryCount: 0,
                },
            };

            await recordInvocation({
                tenantId: ctx.tenantId,
                invocationId,
                resolvedModel,
                aliasId,
                routeIndex,
                invocationType: 'image_process',
                usage,
                cost,
                latencyMs,
                prompt: promptAttribution,
                caller,
                generation,
                mode,
            });

            return {
                invocationId,
                invocationType: 'image_process',
                response: invokeResponse,
                usage,
                cost,
                latencyMs,
                resolvedModel: {
                    modelId: resolvedModel.modelId,
                    providerId: resolvedModel.providerId,
                    providerModelId: resolvedModel.providerModelId,
                    region: resolvedModel.region,
                },
                aliasId,
                routeIndex,
            };
        }

        // Chat/completion. Under an output contract this routes through
        // the contract executor, which picks the mechanism (constrained decoding,
        // forced tool, prompt instruction + validation) the enforcement mode
        // requires. Without one it is a plain generateText.
        const schema = compiled?.output?.resolvedSchema ?? null;
        const enforcement = gates?.enforcement ?? null;

        let text: string;
        let structuredObject: unknown = null;
        let violations: { path: string; message: string }[] = [];
        let attempts = 1;
        let finishReason: string;
        let rawUsage: { promptTokens?: number; completionTokens?: number };
        let cacheTokens: Pick<UsageQuantities, 'cacheReadTokens' | 'cacheWriteTokens'> = {};
        let toolCalls: { id: string; name: string; arguments: Record<string, unknown> }[];

        if (enforcement && schema) {
            const contractReasoning = reasoningCallSettings(resolvedModel, request.input);
            const executed = await executeWithContract({
                model: aiModel,
                messages,
                schema,
                enforcement,
                strict: compiled?.output?.strict ?? false,
                tools,
                toolChoice: request.input.toolChoice,
                temperature: contractReasoning.temperature,
                maxTokens: contractReasoning.maxTokens,
                ...(contractReasoning.providerOptions
                    ? { providerOptions: contractReasoning.providerOptions }
                    : {}),
                ...(args.abortSignal ? { abortSignal: args.abortSignal } : {}),
            });
            text = executed.text;
            structuredObject = executed.object;
            violations = executed.violations;
            attempts = executed.attempts;
            finishReason = executed.finishReason;
            rawUsage = executed.usage;
            // Contracted prompts are cached the same way as plain ones, so their
            // cache tokens are billed at the cache rates too (ML-022).
            cacheTokens = cacheTokensOf(executed.usage);
            toolCalls = executed.toolCalls;
            promptAttribution.enforcementApplied = executed.enforcementApplied;
        } else {
            const reasoning = reasoningCallSettings(resolvedModel, request.input);
            const result = await generateText({
                model: aiModel,
                messages,
                // System messages come from the compiled prompt (its system segments and
                // the service's appended instructions) and keep their place in the
                // conversation, as before AI SDK 7.
                allowSystemInMessages: true,
                // Media parts the model cannot fetch itself are downloaded HERE; the
                // URL is caller-supplied, so through the safe fetch with a media cap.
                experimental_download: safeAiSdkDownload,
                tools,
                toolChoice: request.input.toolChoice,
                temperature: reasoning.temperature,
                maxOutputTokens: reasoning.maxTokens,
                ...(reasoning.providerOptions ? { providerOptions: reasoning.providerOptions } : {}),
                ...(args.abortSignal ? { abortSignal: args.abortSignal } : {}),
            });
            text = result.text;
            finishReason = result.finishReason;
            // The provider's own counts (see infra/ai-usage.ts): since AI SDK 5 the
            // normalized input total includes cached tokens, which are priced apart.
            const counts = providerTokenCounts(result.usage);
            rawUsage = counts;
            cacheTokens = cacheTokensOf(counts);
            toolCalls = (result.toolCalls ?? []).map((tc) => ({
                id: tc.toolCallId,
                name: tc.toolName,
                arguments: (tc.input ?? {}) as Record<string, unknown>,
            }));
        }

        const latencyMs = Date.now() - startTime;

        // Calculate cost. Cache-read and cache-write tokens are billed at
        // their own rates (roughly 0.1x and 1.25x of input), and this service
        // writes cache points itself through the IR translator — so omitting them,
        // as this did, under-recorded every cached prompt on the busiest path in
        // the service.
        // Only what the provider actually reported. A `?? 0` here fabricates a
        // MEASUREMENT: it reads as "this turn consumed no tokens" and prices at $0,
        // where an absent count means the provider told us nothing and the amount is
        // unknown. The declaration below is what turns that into an explicit unknown.
        const usage: UsageQuantities = {
            ...(rawUsage.promptTokens !== undefined ? { inputTokens: rawUsage.promptTokens } : {}),
            ...(rawUsage.completionTokens !== undefined
                ? { outputTokens: rawUsage.completionTokens }
                : {}),
            ...cacheTokens,
        };
        const cost = calculateCost(resolvedModel, usage, {
            // Cache units are declared only when the provider REPORTED them: reported
            // means billed, so a model without a cache rate must report the amount
            // unknown rather than charging the prompt as if it had no cache. A model
            // that never reports them is not asked for a rate it has no reason to hold.
            expected: [
                'inputTokens',
                'outputTokens',
                ...(Object.keys(cacheTokens) as UsageUnit[]),
            ],
        });

        // Build response
        const outputMessages: Message[] = text ? [{ role: 'assistant' as const, content: text }] : [];

        const generation = generationOf(invocationId, resolvedModel, promptAttribution);
        // A transcript-method segmentation prompt: the text model answered the
        // same `{definition: [{start_time, end_time, metadata}]}` map Pegasus does, so
        // the segments are normalized here and the `analyze-video` node reads one
        // shape whichever time source ran. Prose stays text, nothing is lost.
        const transcriptSegments =
            compiled?.segmentation?.timeSource === 'transcript_cues'
                ? transcriptSegmentsOf(structuredObject ?? text)
                : null;

        const response = {
            output: {
                messages: outputMessages,
                toolCalls,
                // The contracted object, when one was produced. Present alongside
                // the text rather than replacing it so a caller can see what the
                // model actually said even when validation failed.
                ...(structuredObject !== null ? { object: structuredObject } : {}),
                ...(transcriptSegments ? { segments: transcriptSegments } : {}),
            },
            usage,
            cost,
            generation,
            provider: {
                id: resolvedModel.providerId,
                modelId: resolvedModel.providerModelId,
                region: resolvedModel.region,
            },
            diagnostics: {
                invocationId,
                resolvedModelId: resolvedModel.modelId,
                aliasId,
                routeIndex,
                latencyMs,
                retryCount: 0,
                finishReason,
                ...(compiled
                    ? {
                          promptId: compiled.promptId,
                          promptVersion: compiled.version,
                          estimatedPromptTokens: compiled.estimatedTokens,
                      }
                    : {}),
                ...(enforcement
                    ? {
                          enforcementMode: promptAttribution.enforcementApplied,
                          enforcementDegraded: enforcement.degraded,
                          enforcementRequested: enforcement.requestedMode,
                          contractAttempts: attempts,
                      }
                    : {}),
                // Surfaced rather than thrown: a response that fails validation
                // may still be usable, and the caller is the only one who can
                // decide. Silently returning it as if it conformed would be the
                // real failure.
                ...(violations.length > 0 ? { schemaViolations: violations } : {}),
                ...(gates?.fit.adaptations.some((a) => a.shown)
                    ? { adaptations: gates.fit.adaptations.filter((a) => a.shown) }
                    : {}),
                ...(gates?.fit.warnings.length ? { fitWarnings: gates.fit.warnings } : {}),
            },
        };

        // Steps 12-13: Persist usage/cost BEFORE returning. Awaited (not
        // fire-and-forget) so the writes complete before Lambda freezes the
        // execution context on return — un-awaited writes race the freeze and
        // silently under-count / lag the usage view.
        await recordInvocation({
            tenantId: ctx.tenantId,
            invocationId,
            resolvedModel,
            aliasId,
            routeIndex,
            invocationType: 'chat',
            usage,
            cost,
            latencyMs,
            prompt: promptAttribution,
            caller,
            generation,
            mode,
        });

        return {
            invocationId,
            invocationType: 'chat',
            response,
            usage,
            cost,
            latencyMs,
            resolvedModel: {
                modelId: resolvedModel.modelId,
                providerId: resolvedModel.providerId,
                providerModelId: resolvedModel.providerModelId,
                region: resolvedModel.region,
            },
            aliasId,
            routeIndex,
        };
    }
}

/**
 * The output size an image request asked for, as `"{width}x{height}"`.
 *
 * Read from the raw provider payload because that is the only place it exists on
 * this path: the response carries base64 bytes, not dimensions. It feeds two
 * things — megapixels, which is how the fal FLUX family is billed, and the tier
 * name, which is how Titan Image and Nova Canvas differentiate the price of the
 * same single image. Returns undefined when the payload does not declare one, so
 * neither is invented.
 */
function declaredImageSize(payload: unknown): string | undefined {
    if (!payload || typeof payload !== 'object') return undefined;
    const record = payload as Record<string, unknown>;
    // Providers spell this three ways: a `size` string, explicit width/height, or
    // nested under an image-generation config block.
    const nested = record.imageGenerationConfig as Record<string, unknown> | undefined;
    const size = record.size ?? nested?.size;
    if (typeof size === 'string') return size;
    const width = numberOrUndefined(record.width ?? nested?.width);
    const height = numberOrUndefined(record.height ?? nested?.height);
    return width && height ? `${width}x${height}` : undefined;
}

// ─── Helpers ──────────────────────────────────────────────────────────

/** A finite non-negative number, or undefined for anything else. */
function numberOrUndefined(value: unknown): number | undefined {
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined;
}

/**
 * The cache counts a provider reported, and only those. Shared by the plain and
 * contracted chat paths so neither can drop them on the way to the cost calculator.
 */
function cacheTokensOf(counts: {
    cacheReadTokens?: number;
    cacheWriteTokens?: number;
}): Pick<UsageQuantities, 'cacheReadTokens' | 'cacheWriteTokens'> {
    return {
        ...(counts.cacheReadTokens !== undefined ? { cacheReadTokens: counts.cacheReadTokens } : {}),
        ...(counts.cacheWriteTokens !== undefined
            ? { cacheWriteTokens: counts.cacheWriteTokens }
            : {}),
    };
}

/**
 * How many images a raw Bedrock image response returned.
 *
 * The billable quantity for every image model, and it has to be read from the
 * provider payload because `InvokeModel` is called directly here — no AI SDK
 * wrapper reports usage for this path. Two shapes cover the supported providers:
 * `images` (Titan Image, Nova Canvas, Stability SD3/Ultra) and `artifacts`
 * (Stability SDXL).
 *
 * An unrecognized shape counts as ONE and warns, rather than zero. Zero is not a
 * cautious default here: it is the assertion that no image was produced, which
 * prices a real charge at $0 — the exact failure this counting exists to end. One
 * is the smallest quantity that is certainly true of a successful image call, and
 * the warning names the shape so the real count can be added.
 */
function countGeneratedImages(body: unknown): number {
    if (body && typeof body === 'object') {
        const record = body as Record<string, unknown>;
        for (const key of ['images', 'artifacts'] as const) {
            if (Array.isArray(record[key])) return (record[key] as unknown[]).length;
        }
        logger.warn('Unrecognized image response shape — counting one image', {
            keys: Object.keys(record).slice(0, 10),
        });
    }
    return 1;
}

/**
 * Resolve `kind: "asset"` media refs into `kind: "url"` refs, in place of the
 * caller having to presign anything.
 *
 * A separate async pre-pass rather than a branch inside `toCoreMessages`
 * because that function is synchronous and shared with paths that can never
 * carry an asset ref; after this substitution an asset-referenced part is
 * indistinguishable from one that arrived with a URL, so everything downstream
 * (fetchability validation, provider translation, cost, batch) is untouched.
 *
 * Resolves in parallel across parts: a bin-sourced request may reference many
 * assets, and the resolves are independent tenant-scoped reads.
 */
async function resolveAssetRefsInMessages(
    messages: Message[],
    tenantId: string | undefined,
): Promise<Message[]> {
    const hasAssetRef = messages.some(
        (m) =>
            typeof m.content !== 'string' &&
            m.content.some((p) => p.type === 'media' && p.ref.kind === 'asset'),
    );
    if (!hasAssetRef) return messages;

    return Promise.all(
        messages.map(async (message): Promise<Message> => {
            if (typeof message.content === 'string') return message;
            const content = await Promise.all(
                message.content.map(async (part) => {
                    if (part.type !== 'media' || part.ref.kind !== 'asset') return part;
                    // Validation guarantees assetId is present for 'asset' kind.
                    const signedUrl = await resolveAssetUrl({
                        assetId: part.ref.assetId as string,
                        mediaType: part.mediaType,
                        accepts: part.ref.accepts,
                        tenantId,
                    });
                    return {
                        ...part,
                        ref: { kind: 'url' as const, url: signedUrl },
                    };
                }),
            );
            return { ...message, content };
        }),
    );
}

/**
 * Refuse a media part the resolved model cannot accept, before the provider call.
 *
 * Without this the request is sent anyway and the provider answers on its own
 * terms. Asking `amazon.nova-lite-v1:0` (declared TEXT, IMAGE, VIDEO) to read an
 * audio asset produced:
 *
 *   1 validation error detected: Value at
 *   'messages.1.member.content.2.member.document.format' failed to satisfy
 *   constraint: Member must satisfy enum value set: [docx, csv, html, txt, ...]
 *
 * — because a non-image media part is sent as a `file`, which Bedrock reads as a
 * document. Nothing in that names the actual problem, and the call is billed.
 * The catalog already knows the answer, so check it here and say so.
 */
function assertModalitiesSupported(
    messages: Message[],
    resolvedModel: { providerModelId: string; inputModalities?: string[] },
): void {
    const declared = (resolvedModel.inputModalities ?? []).map((m) => m.toUpperCase());
    if (declared.length === 0) return; // Unknown capability: let the provider decide.

    const requested = new Set<string>();
    for (const message of messages) {
        if (typeof message.content === 'string') continue;
        for (const part of message.content) {
            if (part.type === 'media') requested.add(part.mediaType.toUpperCase());
        }
    }

    // DOCUMENT is the one media kind a text model legitimately accepts, and no
    // provider declares it as a modality — so it is never checked here.
    const unsupported = [...requested].filter(
        (m) => m !== 'DOCUMENT' && !declared.includes(m),
    );
    if (unsupported.length > 0) {
        throw new InvocationInputError(
            `Model '${resolvedModel.providerModelId}' does not accept ` +
                `${unsupported.join(', ').toLowerCase()} input ` +
                `(it accepts ${declared.join(', ').toLowerCase()})`,
        );
    }
}

/**
 * Convert the API's own message shape into AI SDK `ModelMessage`s.
 *
 * Used only for ad-hoc (non-prompt) invocations. Media refs are mapped to real
 * image/file parts here too — v1 `JSON.stringify`d them, so an ad-hoc multimodal
 * request was just as broken as a prompt-driven one.
 */
function toCoreMessages(messages: Message[]): ModelMessage[] {
    return messages.map((message): ModelMessage => {
        if (typeof message.content === 'string') {
            return { role: message.role, content: message.content } as ModelMessage;
        }

        const parts = message.content.map((part) => {
            if (part.type === 'text') return { type: 'text' as const, text: part.text };
            // Same reachability rule as the IR path, via the same helper: an
            // s3:// ref parses as a URL but no provider can fetch it. Presigning
            // belongs to the caller (the `presign-url` node exists for this), so
            // name the problem rather than sending an unreachable reference.
            const url = part.ref.kind === 'url' ? fetchableMediaUrl(part.ref.url ?? '') : null;
            if (!url) {
                return {
                    type: 'text' as const,
                    text: `[media reference requires a presigned https URL: ${part.ref.url ?? `${part.ref.bucket ?? ''}/${part.ref.key ?? ''}`}]`,
                };
            }
            const mimeType = mimeTypeForUrl(url.href, part.mediaType);
            if (part.mediaType === 'image') {
                return { type: 'image' as const, image: url, mediaType: mimeType };
            }
            return { type: 'file' as const, data: url, mediaType: mimeType };
        });

        // System and assistant turns are `content: string` in the SDK; only a user
        // turn takes a parts array.
        if (message.role === 'user') {
            return { role: 'user', content: parts } as ModelMessage;
        }
        const text = parts
            .filter((p): p is { type: 'text'; text: string } => p.type === 'text')
            .map((p) => p.text)
            .join('\n\n');
        return { role: message.role, content: text } as ModelMessage;
    });
}

/**
 * Build the AI SDK `ToolSet` from tool definitions, or undefined when empty.
 *
 * `argumentsSchema` is plain JSON Schema. The AI SDK reads a bare object in `parameters`
 * as a Zod schema (`_def.typeName`), so it must be wrapped with `jsonSchema()`; passing it
 * raw fails every tool-bearing call with "Cannot read properties of undefined (reading
 * 'typeName')" before the provider is reached.
 */
export function buildToolSet(
    definitions: { name: string; description: string; argumentsSchema: Record<string, unknown> }[],
): ToolSet | undefined {
    if (definitions.length === 0) return undefined;
    const set: ToolSet = {};
    for (const definition of definitions) {
        set[definition.name] = {
            description: definition.description,
            // eslint-disable-next-line @typescript-eslint/no-explicit-any -- JSON Schema is untyped here
            inputSchema: jsonSchema(definition.argumentsSchema as any),
        };
    }
    return set;
}

/**
 * Write the invocation record and publish `ModelInvoked`, together.
 *
 * One helper for all four call paths so prompt attribution cannot be attached to
 * some and forgotten on others — which is precisely how the usage-ingest worker
 * came to receive `ModelInvoked` events with no `prompt_id` and drop every one.
 */
/**
 * The provenance snapshot for one call: what was called, as it was at that moment.
 * Built once per invocation and shared by the response, the record and the event.
 */
function generationOf(
    invocationId: string,
    resolvedModel: { modelId: string; providerId: string; providerModelId: string; displayName?: string },
    prompt: PromptAttribution,
): GenerationSnapshot {
    return generationSnapshot({
        invocationId,
        model: resolvedModel,
        prompt: prompt.promptId
            ? {
                  promptId: prompt.promptId,
                  // A draft run has no version; the snapshot records it as such.
                  version: prompt.promptVersion ?? 'draft',
                  name: prompt.promptName,
                  slug: prompt.promptSlug,
              }
            : null,
        enforcementMode: prompt.enforcementApplied ?? null,
    });
}

async function recordInvocation(args: {
    tenantId: string;
    invocationId: string;
    resolvedModel: {
        modelId: string;
        providerId: string;
        providerModelId: string;
        region: string;
        displayName?: string;
    };
    aliasId: string | null;
    routeIndex: number | null;
    invocationType: InvocationType;
    /**
     * Measured billable quantities. Token counts stay required (every existing
     * reader expects them) while the media dimensions are supplied only by the
     * paths that measure them.
     */
    usage: UsageQuantities;
    cost: ReturnType<typeof calculateCost>;
    latencyMs: number;
    prompt: PromptAttribution;
    caller: CallerAttribution;
    /**
     * How the call was made. Splits sync from async usage in the invocation
     * record, which is the only way a cost report can tell a 30-second chat
     * apart from a 12-minute queued one.
     */
    mode: 'sync' | 'async';
    /** The snapshot the response already returned, so record, event and caller agree. */
    generation: GenerationSnapshot;
}): Promise<void> {
    const executedAt = new Date().toISOString();
    const { resolvedModel, caller, generation } = args;
    // The full snapshot and variables, inline when they fit the event budget,
    // otherwise in the runtime-data bucket (`prompts/`) with `payloadRef` on both the record and the event.
    let prompt = args.prompt;
    try {
        prompt = await offloadIfOversized(args.prompt, {
            tenantId: args.tenantId,
            invocationId: args.invocationId,
        });
    } catch (err) {
        logger.error('Failed to offload the execution payload; recording the hash only', { error: String(err) });
        const { compiledPrompt: _c, promptVariables: _v, ...rest } = args.prompt;
        prompt = { ...rest, payloadTruncated: true };
    }

    await Promise.allSettled([
        writeInvocationRecord({
            tenantId: args.tenantId,
            invocationId: args.invocationId,
            generation,
            logicalModelId: resolvedModel.modelId,
            aliasId: args.aliasId,
            routeIndex: args.routeIndex,
            provider: resolvedModel.providerId,
            providerModelId: resolvedModel.providerModelId,
            region: resolvedModel.region,
            invocationType: args.invocationType,
            mode: args.mode,
            usage: args.usage,
            cost: {
                totalCost: args.cost.totalCost,
                currency: args.cost.currency,
                // The complete point-in-time rate snapshot: an image or audio rate
                // is recorded here or nowhere, and a total nobody can trace to its
                // rates is a number nobody can defend against the bill.
                appliedRates: args.cost.appliedRates,
                // Names the units a priced model could not price — the difference
                // between "no pricing" and "no pricing for what this consumed".
                unpricedUnits: args.cost.unpricedUnits,
                // Which rate table produced the amount. The same quantity under
                // batch rates is a different charge.
                variant: args.cost.variant,
                tier: args.cost.tier,
                pricingSource: args.cost.pricingSource,
                pricingEffectiveDate: args.cost.pricingEffectiveDate,
                // Kept so a cost report can distinguish "unknown" from "zero".
                reason: args.cost.reason,
            },
            latencyMs: args.latencyMs,
            retryCount: 0,
            routesTried: [],
            status: 'success',
            errorCode: null,
            executedAt,
            ...prompt,
            ...caller,
        }).catch((err) => {
            logger.error('Failed to write invocation record', { error: String(err) });
        }),
        publishEvent({
            source: EVENT_SOURCE,
            detailType: 'ModelInvoked',
            schemaVersion: SCHEMA_VERSION,
            tenantId: args.tenantId,
            timestamp: executedAt,
            invocationId: args.invocationId,
            generation,
            logicalModelId: resolvedModel.modelId,
            provider: resolvedModel.providerId,
            providerModelId: resolvedModel.providerModelId,
            invocationType: args.invocationType,
            usage: args.usage,
            cost: args.cost,
            latencyMs: args.latencyMs,
            retryCount: 0,
            aliasId: args.aliasId,
            routeIndex: args.routeIndex,
            region: resolvedModel.region,
            ...prompt,
            ...caller,
        }).catch((err) => {
            logger.error('Failed to publish ModelInvoked event', { error: String(err) });
        }),
    ]);
}

/**
 * How long a synchronous Bedrock Pegasus call may run: API Gateway answers at 29 s,
 * so the call is abandoned first and the caller gets a typed timeout, not a bare 504.
 */
const BEDROCK_PEGASUS_SYNC_BUDGET_MS = 24_000;

/**
 * Seconds of video one pass analyses: the requested window, or the whole video when
 * its duration is known. `undefined` when neither says, so the cost is unknown rather
 * than invented. Never more than Bedrock's two-hour ceiling for a single request.
 */
export function analysedVideoSeconds(input: {
    mediaDurationSec?: number;
    analysisStartSec?: number;
    analysisEndSec?: number;
}): number | undefined {
    const start = input.analysisStartSec ?? 0;
    const end = input.analysisEndSec ?? input.mediaDurationSec;
    if (end === undefined || !(end > start)) return undefined;
    return Math.min(end - start, BEDROCK_PEGASUS_MAX_SECONDS);
}

/**
 * Run a video-analysis invocation against TwelveLabs Pegasus.
 *
 * Split out because the request shape shares almost nothing with a chat call:
 * the prompt is flattened (Pegasus has no roles), media becomes named
 * `media_sources`, and under `segment_definition_array` enforcement the contract's
 * segment definitions ARE the request rather than a schema attached to it.
 */
async function invokeVideoAnalysis(args: {
    request: InvokeRequest;
    ctx: { tenantId: string; userId: string; correlationId: string };
    invocationId: string;
    startTime: number;
    resolvedModel: Parameters<typeof buildDestinationProfile>[0];
    providerCredentials: { apiKey?: string; endpoint?: string } | undefined;
    compiled: CompileResult | null;
    resolvedIr: ResolvedIr | null;
    pegasusDefinitions: PegasusSegmentDefinition[] | undefined;
    gates: GateOutcome | null;
    aliasId: string | null;
    routeIndex: number | null;
    promptAttribution: PromptAttribution;
    caller: CallerAttribution;
    mode: 'sync' | 'async';
    providerTask?: ExecuteInvocationArgs['providerTask'];
    deadlineAt?: number;
}): Promise<InvocationSuccess> {
    const {
        request,
        ctx,
        invocationId,
        startTime,
        resolvedModel,
        providerCredentials,
        compiled,
        resolvedIr,
        pegasusDefinitions,
        gates,
        aliasId,
        routeIndex,
        promptAttribution,
        caller,
        mode,
    } = args;

    const mediaSources: PegasusMediaSource[] = [];
    let prompt: string | undefined;

    if (compiled && resolvedIr) {
        // `<@name>` is spliced where the author placed the reference image.
        const flattened = flattenIrToPrompt(resolvedIr, pegasusInlineToken);
        prompt = flattened.prompt;
        for (const media of flattened.media) {
            if (!media.url) continue;
            mediaSources.push({
                // A reference image keeps its variable name so a definition's
                // `<@name>` resolves; the asset under analysis is `main`.
                name: media.purpose === 'reference' && media.name ? media.name : 'main',
                url: media.url,
                type: media.mediaClass === 'video' ? 'video' : 'image',
            });
        }
    } else {
        const textParts = (request.input.messages ?? [])
            .map((m) => (typeof m.content === 'string' ? m.content : ''))
            .filter(Boolean);
        prompt = textParts.join('\n\n');
    }

    // An explicit video reference is the asset under analysis and takes
    // precedence over anything the prompt carried. `videoS3Uri` is preferred over
    // `videoUrl` by a pipeline node because the adapter presigns it with a TTL
    // that survives a queued provider task; a caller-minted URL may not.
    const explicitVideo = request.input.videoS3Uri ?? request.input.videoUrl;
    if (explicitVideo) {
        const withoutVideo = mediaSources.filter((source) => source.type !== 'video');
        mediaSources.length = 0;
        mediaSources.push({ name: 'main', url: explicitVideo, type: 'video' }, ...withoutVideo);
    }

    if (!mediaSources.some((source) => source.type === 'video') && !request.input.videoId) {
        throw new InvocationInputError(
            "mode 'video-analyze' requires input.videoS3Uri, input.videoUrl, input.videoId, or a prompt carrying a video reference",
        );
    }

    // Under `segment_definition_array` the definitions replace the prompt
    // entirely: sending both is the mode conflict the adapter rejects.
    const useSegmentDefinitions =
        gates?.enforcement?.mode === 'segment_definition_array' && (pegasusDefinitions?.length ?? 0) > 0;

    const pegasusRequest: PegasusRequest = {
        model: resolvedModel as PegasusRequest['model'],
        credentials: providerCredentials ?? {},
        ...(useSegmentDefinitions ? { segmentDefinitions: pegasusDefinitions } : { prompt }),
        mediaSources,
        videoId: request.input.videoId,
        maxTokens: request.input.maxTokens,
        temperature: request.input.temperature,
        startTime: request.input.analysisStartSec,
        endTime: request.input.analysisEndSec,
        // The segment duration lives on the prompt; a caller value still wins.
        minSegmentDuration:
            request.input.minSegmentDurationSec ?? compiled?.segmentation?.segmentDuration?.min ?? undefined,
        maxSegmentDuration:
            request.input.maxSegmentDurationSec ?? compiled?.segmentation?.segmentDuration?.max ?? undefined,
    };

    // Three transports share everything above and below this point: the TwelveLabs
    // task (queued SaaS), the TwelveLabs inline call, and Amazon Bedrock. A queued
    // job whose alias has since been re-pointed at another provider is driven by the
    // provider it resolves to NOW, never by the transport it was queued under.
    let result: PegasusResult;
    let bedrock: BedrockPegasusResult | null = null;
    if (isBedrockPegasus(resolvedModel)) {
        if (mode === 'sync' && useSegmentDefinitions) {
            // One Bedrock call runs for the whole analysis — about a minute and a half
            // for a 24-minute programme — which no API Gateway request survives.
            throw new PegasusError(
                'Pegasus segmentation (time_based_metadata) runs only as an asynchronous job. ' +
                    'Resubmit with "async": true and collect the result from GET /v1/models/jobs/{jobId}.',
                409,
                false,
                'PEGASUS_ASYNC_REQUIRED',
            );
        }
        bedrock = await invokeBedrockPegasus({
            request: pegasusRequest,
            bucketOwner: process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID || undefined,
            deadlineAt: args.deadlineAt ?? Date.now() + BEDROCK_PEGASUS_SYNC_BUDGET_MS,
            // Streamed in the worker: Bedrock sends a keep-alive chunk every ~30 s,
            // so a six-minute call never holds an idle connection.
            stream: mode === 'async',
            mediaDurationSec: request.input.mediaDurationSec,
        });
        result = bedrock;
    } else if (resolvedModel.providerId === 'twelvelabs') {
        result = args.providerTask
            ? await runPegasusTask(pegasusRequest, args.providerTask)
            : await invokePegasus(pegasusRequest);
    } else {
        throw new InvocationInputError(
            `mode 'video-analyze' needs a TwelveLabs Pegasus destination (on TwelveLabs or on Amazon ` +
                `Bedrock); ${resolvedModel.providerId}/${resolvedModel.providerModelId} is not one`,
        );
    }

    const latencyMs = Date.now() - startTime;
    // Pegasus bills per second of input video, one full pass per segment definition.
    // Neither transport reports the seconds it processed, so they come from the
    // caller's `mediaDurationSec` (or the analysis window); absent, the usage records
    // no video seconds and the cost is reported unknown rather than understated.
    const analysedSeconds = analysedVideoSeconds(request.input);
    const videoSeconds =
        analysedSeconds !== undefined ? { videoSeconds: analysedSeconds * result.passCount } : {};
    const usage: UsageQuantities = bedrock
        ? {
              ...(bedrock.inputTokensMeasured ? { inputTokens: result.usage.promptTokens } : {}),
              ...(bedrock.outputTokensMeasured ? { outputTokens: result.usage.completionTokens } : {}),
              ...videoSeconds,
          }
        : {
              inputTokens: result.usage.promptTokens,
              outputTokens: result.usage.completionTokens,
              ...videoSeconds,
          };
    const cost = bedrock
        ? calculateCost(resolvedModel, usage, { expected: ['videoSeconds', 'outputTokens'] })
        : calculateCost(resolvedModel, usage);

    promptAttribution.passCount = result.passCount;

    const generation = generationOf(invocationId, resolvedModel, promptAttribution);
    const response = {
        output: {
            text: result.text,
            segments: result.segments,
        },
        usage,
        cost,
        generation,
        provider: {
            id: resolvedModel.providerId,
            modelId: resolvedModel.providerModelId,
            region: resolvedModel.region,
        },
        diagnostics: {
            invocationId,
            resolvedModelId: resolvedModel.modelId,
            aliasId,
            routeIndex,
            latencyMs,
            retryCount: 0,
            // Surfaced because it is a cost multiplier the caller is billed for,
            // not an implementation detail.
            passCount: result.passCount,
            segmentCount: result.segments.length,
            mode: useSegmentDefinitions ? 'time_based_metadata' : 'general',
            finishReason: result.finishReason,
            ...(args.providerTask?.handles[0]
                ? { providerTaskId: args.providerTask.handles[0].invocationArn }
                : {}),
            // What was actually sent to Bedrock, and whether it left the geography:
            // a `global` route is the one a tenant had to opt into.
            ...(bedrock
                ? {
                      inferenceProfileId: bedrock.invokedModelId,
                      inferenceRoute: bedrock.inferenceRoute,
                      ...(bedrock.maxOutputTokens !== undefined
                          ? { maxOutputTokens: bedrock.maxOutputTokens }
                          : {}),
                  }
                : {}),
            ...(compiled
                ? { promptId: compiled.promptId, promptVersion: compiled.version }
                : {}),
        },
    };

    await recordInvocation({
        tenantId: ctx.tenantId,
        invocationId,
        resolvedModel,
        aliasId,
        routeIndex,
        invocationType: 'video_analysis',
        usage,
        cost,
        latencyMs,
        prompt: promptAttribution,
        caller,
        generation,
        mode,
    });

    return {
        invocationId,
        invocationType: 'video_analysis',
        response,
        usage,
        cost,
        latencyMs,
        resolvedModel: {
            modelId: resolvedModel.modelId,
            providerId: resolvedModel.providerId,
            providerModelId: resolvedModel.providerModelId,
            region: resolvedModel.region,
        },
        aliasId,
        routeIndex,
    };
}

/**
 * Drive a Pegasus analysis as a provider-side task, one pickup at a time.
 *
 * First pickup: submit and signal pending. Later pickups: read the task — still
 * running signals pending again, `failed` is a non-retryable {@link PegasusError}
 * carrying TwelveLabs' own reason, `ready` returns the normalized result.
 *
 * The task id rides the generic provider handle (`invocationArn`), the same
 * reuse the Transcribe processor makes, so `run-job.ts` persists and restores it
 * without a Pegasus-specific field. `outputS3Uri` records the analysis mode,
 * because the normalizer must know whether `data` is prose or a segment map and
 * a restored handle is the only thing a later pickup has.
 */
async function runPegasusTask(
    request: PegasusRequest,
    task: NonNullable<ExecuteInvocationArgs['providerTask']>,
): Promise<PegasusResult> {
    const analysisMode = analysisModeOf(request);
    const existing = task.handles[0];

    if (!existing) {
        const submitted = await submitPegasusTask(request, task.idempotencyKey);
        throw new ProviderTaskPendingSignal([
            {
                itemIndex: 0,
                itemId: 'video',
                invocationArn: submitted.taskId,
                outputS3Uri: `twelvelabs-analyze:${analysisMode}`,
                status: 'InProgress',
            },
        ]);
    }

    const state = await getPegasusTask(
        existing.invocationArn,
        request.credentials,
        request.segmentDefinitions?.length ? request.segmentDefinitions.length : 1,
        analysisMode,
    );

    if (state.status === 'failed') {
        throw new PegasusError(
            `TwelveLabs Pegasus task '${existing.invocationArn}' failed: ${state.failureMessage}`,
            422,
            false,
            'PEGASUS_TASK_FAILED',
        );
    }
    if (state.status !== 'ready' || !state.result) {
        throw new ProviderTaskPendingSignal([{ ...existing, status: 'InProgress' }]);
    }
    return state.result;
}


/**
 * Map the typed `input.reasoning` option onto provider call settings.
 *
 * Bedrock: `providerOptions.bedrock.reasoningConfig`, which the AI SDK translates per model
 * family. Amazon Nova 2 takes `{ type: 'enabled', maxReasoningEffort }` (sent as Nova's
 * `reasoningConfig`; at `high` effort Nova refuses temperature and maxTokens, so both are
 * dropped there). Anthropic Claude takes `{ type: 'adaptive', maxReasoningEffort }` (sent as
 * adaptive `thinking` plus `output_config.effort`), and thinking excludes `temperature`.
 *
 * This used to hand-build Nova's `additionalModelRequestFields.reasoningConfig` for EVERY
 * Bedrock model, so any reasoning request to Claude failed with "reasoningConfig: Extra
 * inputs are not permitted" (verified live on Claude Sonnet 5.5; Nova rejects `adaptive`).
 * Other providers: unchanged settings, option ignored.
 */
export function reasoningCallSettings(
    model: { providerId: string; providerModelId?: string },
    input: { reasoning?: { effort: 'low' | 'medium' | 'high' }; temperature?: number; maxTokens?: number },
): { temperature?: number; maxTokens?: number; providerOptions?: ProviderMetadata } {
    const effort = input.reasoning?.effort;
    if (!effort || model.providerId !== 'bedrock') {
        return { temperature: input.temperature, maxTokens: input.maxTokens };
    }
    if (isAnthropicBedrockModel(model.providerModelId)) {
        return {
            temperature: undefined,
            maxTokens: input.maxTokens ?? 8000,
            providerOptions: {
                bedrock: { reasoningConfig: { type: 'adaptive', maxReasoningEffort: effort } },
            },
        };
    }
    return {
        temperature: effort === 'high' ? undefined : input.temperature,
        maxTokens: effort === 'high' ? undefined : (input.maxTokens ?? 8000),
        providerOptions: {
            bedrock: { reasoningConfig: { type: 'enabled', maxReasoningEffort: effort } },
        },
    };
}

/** True for a Claude model id on Bedrock, bare or behind any inference-profile prefix. */
function isAnthropicBedrockModel(providerModelId: string | undefined): boolean {
    return /(^|\.)anthropic\./.test(providerModelId ?? '');
}
