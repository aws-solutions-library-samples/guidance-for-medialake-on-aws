/**
 * Domain event definitions for the AI Model Service.
 *
 * All 15 events per spec v2 Section 5.
 * Pure TypeScript — NO AWS SDK imports.
 *
 * Every event includes:
 *   - source: 'media-lake.models'
 *   - schemaVersion: '1.0'
 *   - tenantId
 *   - timestamp (ISO 8601)
 *
 * The event publisher (infra/event-publisher.ts) auto-injects
 * eventId, correlationId, and performedBy from request context.
 *
 */

import type { GenerationSnapshot } from './provenance.js';
import type {
    Capability,
    CostResult,
    ModelStatus,
    PolicyMode,
    ProviderType,
    UsageQuantities,
} from './models.js';

// ─── Base Event ───────────────────────────────────────────────────────

export const EVENT_SOURCE = 'media-lake.models' as const;
export const SCHEMA_VERSION = '1.0' as const;

/** Fields common to every domain event */
export interface DomainEvent {
    source: typeof EVENT_SOURCE;
    detailType: string;
    schemaVersion: typeof SCHEMA_VERSION;
    tenantId: string;
    timestamp: string;
}

// ─── Caller Attribution ───────────────────────────────────────────────

/**
 * Which service invoked, and on behalf of which of its entities.
 *
 * Every caller already sends `X-Source-Service` — the node middleware sends
 * `pipeline-node`, and `infra/integration-client.ts` documents the header as
 * "the only signal for which service is calling", because a REQUEST authorizer
 * sees no `requestContext.identity.userArn`. Until now the route received it and
 * threw it away, which is the single reason agent and pipeline-node spend could
 * not be attributed: the invocation was recorded, but not who caused it.
 *
 * `callerContext` carries the caller's OWN entity ids. The Models domain does
 * not interpret them — it records them so the owning domain can attribute its
 * spend by subscribing to `ModelInvoked`, exactly as the Prompt Service already
 * does with `promptId`. That is what keeps attribution working without any
 * domain reading another domain's store.
 *
 * Do not treat `sourceService` as authenticated on its own: it is a header, so
 * any caller holding `execute-api` could assert another service's name. Bind it
 * by registering the caller in the ServiceIdentity registry with
 * `requireSignedIdentity`, which forces the SigV4 caller ARN to match the
 * registered role.
 */
export interface CallerAttribution {
    /** Registered service id of the calling service, from `X-Source-Service`. */
    sourceService?: string;
    /** The calling service's own entity ids. Recorded, never interpreted here. */
    callerContext?: CallerContext;
}

/** Entity ids a calling domain may attach so it can attribute its own spend. */
export interface CallerContext {
    agentId?: string;
    agentVersion?: string;
    sessionId?: string;
    turnId?: string;
    pipelineId?: string;
    nodeId?: string;
    executionId?: string;
    /** The run at the top of a chain of child runs; the per-run generation cap counts against it. */
    rootExecutionId?: string;
    /**
     * The pipeline node run that made the call. `executionId` attributes spend to
     * a run; this attributes it to the STEP within the run, so a per-step cost
     * view can join the ledger row to the node run that produced the output.
     */
    nodeRunId?: string;
    runtimeArn?: string;
}

// ─── Invocation Events ────────────────────────────────────────────────

/**
 * What kind of call an invocation was.
 *
 * `video_analysis` covers TwelveLabs Pegasus: it is neither chat (no roles, no
 * turns) nor transcription (it answers questions about content rather than
 * writing down speech), and billing it as either would make per-modality cost
 * reporting wrong.
 */
export type InvocationType =
    | 'chat'
    | 'embedding'
    /** A Strands Decider call: probabilities over declared options (`/decide`). */
    | 'decide'
    /** Image classification or object detection (`/vision`). */
    | 'vision'
    /**
     * Chat on a self-hosted LLM (`vllm-async` on SageMaker async):
     * submit, then poll, so it needs its own processor and the SageMaker deadline rather than
     * the one-shot invoke processor `chat` takes.
     */
    | 'text_generation'
    /**
     * Image segmentation on a self-hosted Segment Anything model (`sam-async` on SageMaker async,
     * `/segment`): submit, then poll, with a mask per instance found.
     */
    | 'image_segmentation'
    /**
     * Video or image super-resolution on a self-hosted SeedVR2 model (`seedvr-async` on SageMaker
     * async, `/upscale`): submit, then poll, with an enlarged MP4 or PNG out.
     */
    | 'media_upscale'
    | 'image_generation'
    | 'image_process'
    /**
     * Generated audio and generated video.
     *
     * Their own types rather than folded into `image_generation`, because the
     * billable quantity is different in kind: fal's audio and video families price
     * per SECOND of output, so recording a clip as an image count would report the
     * quantity the rate card cannot price and the invocation would cost exactly
     * zero. They are async for the same reason `image_generation` is — a five
     * second video outlives an API Gateway integration timeout.
     */
    | 'audio_generation'
    | 'video_generation'
    | 'audio_transcription'
    // Audio-intelligence. Distinct
    // members rather than one `audio_analysis` because they bill differently and are
    // served by different endpoints: separation is GPU wall-clock on a scale-to-zero
    // async endpoint, structure analysis is a shorter CPU/GPU pass that may run
    // serverless. Collapsing them would make per-capability cost reporting — the
    // thing the region-cropping optimization is judged by — impossible.
    | 'audio_separation'
    | 'audio_structure'
    /**
     * AudioShake's analysis models: who speaks when (`diarization`), where music plays
     * (`music_detection`) and which music it is (`music_identification`).
     *
     * Three members rather than one `audio_analysis`, on the reasoning the separation
     * pair above gives: each is its own AudioShake model with its own credit rate, and
     * one type for all three would make per-capability cost reporting — how much of a
     * music-compliance run went to detection versus identification — impossible.
     *
     * Async-only, as `audio_separation` is on AudioShake: each is a task on
     * AudioShake's platform, submitted and then polled, so there is no synchronous
     * answer to wait for, and `deadlineMsFor` gives them the AudioShake poll bound.
     */
    | 'audio_diarization'
    | 'music_detection'
    | 'music_identification'
    | 'video_analysis'
    /**
     * The internal-Lambda ONNX inference modes: speaker segmentation and sentence
     * splitting (m2c-v6 native diarization port).
     *
     * Distinct members, on the same reasoning the audio-analysis pair uses: they are
     * served by different endpoints — two separate digest-pinned container Lambdas with
     * different pinned artifacts — and keeping them apart is what lets cost reporting
     * say how much of a diarization run went to segmentation versus to splitting.
     *
     * They carry NO provider rate card. Both run on functions this deployment owns and
     * bills through its own account, so their processor reports a null cost rather than
     * a zero: a zero would be indistinguishable from a pricing bug, which is the failure
     * `rerank` and the generated-media types above each exist to avoid.
     *
     * Async-only, but NOT for the reason `audio_separation` is. Segmentation is ~1.7 s
     * of inference for 360 s of audio; what it cannot fit is API Gateway's 29-second
     * integration timeout once a cold start, a model download and a caller-chosen chunk
     * size are added. So they run to completion inside one worker invocation and take
     * `deadlineMsFor`'s default bound.
     */
    | 'audio_segmentation'
    /**
     * Speaker voiceprints from audio regions.
     *
     * NOT `embedding`, and the distinction is load-bearing rather than pedantic: that
     * member routes to `embedProcessor`, which drives TwelveLabs Marengo's
     * start-and-poll loop and takes a deadline derived from that loop's own bound. A
     * voiceprint is one synchronous call to a function this deployment owns. Reusing
     * `embedding` would hand the job to a processor that cannot run it.
     */
    | 'audio_embedding'
    | 'text_segmentation'
    /**
     * Word timings for a KNOWN transcript, by CTC forced alignment.
     *
     * Its own type rather than folded into `text_segmentation` for the same reason
     * segmentation and splitting are separate: they are different models on different
     * inputs, and one type for both would make it impossible to report how much of a
     * diarization run went to alignment versus to sentence splitting.
     *
     * NOT `transcribe`: nothing here decodes. The transcript is an INPUT, and the answer
     * is where each of its words sits — which is also why it is billed on audio seconds
     * rather than on anything token-shaped.
     */
    | 'audio_alignment'
    /**
     * A cross-encoder relevance pass over candidate documents.
     *
     * Its own type rather than folded into `chat`, because usage and cost do not resemble a
     * chat call at all: Cohere Rerank on Bedrock is billed per 1,000 QUERIES and consumes no
     * tokens, so recording it as chat would report a zeroed token pair and therefore a cost of
     * exactly zero on every rerank a tenant ran.
     */
    | 'rerank'
    | 'batch';

/** Published on successful synchronous invocation */
export interface ModelInvokedEvent extends DomainEvent {
    detailType: 'ModelInvoked';
    invocationId: string;
    /**
     * Provenance snapshot of what was called (prompt id/version/slug/name, model
     * id/coordinate/name). The lineage projector materialises the ModelInvocation
     * vertex and its PromptVersion/ModelVersion edges from THIS, never from a
     * writer's claim.
     */
    generation?: GenerationSnapshot;
    logicalModelId: string;
    provider: string;
    providerModelId: string;
    invocationType: InvocationType;
    /**
     * Measured billable quantities. Nothing is forced to zero: a media invocation
     * carries seconds or images and no token fields, which is the only way a
     * subscriber can attribute its spend — an event reporting `inputTokens: 0` for
     * a transcription says the work was free.
     */
    usage: UsageQuantities;
    cost: CostResult;
    latencyMs: number;
    retryCount: number;
    aliasId: string | null;
    routeIndex: number | null;
    region: string;
    /**
     * The prompt this invocation executed, when it came from the Prompt Service.
     *
     * Attribution depends entirely on these fields: the Prompt Service's usage
     * ingest worker drops any `ModelInvoked` without a `prompt_id`, so before
     * they were carried here every models-originated prompt execution was
     * silently discarded and per-prompt usage read as zero.
     */
    promptId?: string;
    /** The semantic version compiled; `null` for a draft (playground) run. */
    promptVersion?: string | null;
    promptLabel?: string | null;
    promptRange?: string | null;
    /**
     * The prompt as it was actually rendered for this invocation — with presigned
     * query strings stripped and hashed, never truncated. Above
     * the event budget it is offloaded to the runtime-data bucket (`prompts/` prefix)
     * and `payloadRef` points at it instead. Structural type rather than an import so the event contract
     * stays free of the invocation domain's modules; `parts` mirrors `SnapshotPart`.
     */
    compiledPrompt?: {
        messages: {
            role: string;
            parts: {
                type: string;
                text?: string;
                cacheBoundary?: boolean;
                name?: string;
                purpose?: string;
                assetId?: string;
                accepts?: string;
                mediaUrl?: string;
                libraryCollectionId?: string;
                resourceId?: string;
            }[];
        }[];
        segmentDefinitions?: {
            name: string;
            prompt: string;
            fields: Record<string, unknown>;
        }[];
        estimatedTokens: number;
        hash: string;
    };
    /** The variable values the run used (asset references, never bytes). */
    promptVariables?: Record<string, unknown>;
    /** `s3://bucket/key` of the offloaded snapshot and variables. */
    payloadRef?: string;
    /** The snapshot did not fit the event and no runtime-data bucket was configured. */
    payloadTruncated?: boolean;
    /** `sha256:` digest of the compiled content (the draft digest for a test run). */
    contentDigest?: string;
    /**
     * Why the model ran: `pipeline`, `models_service`, `agent`, `chat` or `test`.
     * Named `executionSource` because the publisher strips a top-level
     * `source` from every detail — it is the EventBridge envelope's field.
     */
    executionSource?: string;
    /** Adaptations the fit check made for this model. */
    adaptations?: { kind: string; message: string; field?: string }[];
    /** Neutral settings dropped because the model does not take them. */
    droppedSettings?: string[];
    /** Enforcement mode actually applied. */
    enforcementApplied?: string;
    /** Independent full passes over the media this invocation billed. */
    passCount?: number;
    /**
     * Which service invoked, and on behalf of which of its entities.
     *
     * Carried for the same reason `promptId` is: a consuming domain filters on
     * its own id to attribute its own spend, without reading this domain's
     * store. Optional, so callers that send neither keep working unchanged.
     */
    sourceService?: string;
    callerContext?: CallerContext;
}

/** Published when invocation fails after all retries */
export interface ModelInvocationFailedEvent extends DomainEvent {
    detailType: 'ModelInvocationFailed';
    invocationId: string;
    logicalModelId: string;
    error: { code: string; message: string };
    routesTried: { modelId: string; error: string; retries: number }[];
    aliasId: string | null;
}

// ─── Model Lifecycle Events ───────────────────────────────────────────

/** Published when a model's status transitions (e.g., active → deprecated) */
export interface ModelStatusChangedEvent extends DomainEvent {
    detailType: 'ModelStatusChanged';
    modelId: string;
    oldStatus: ModelStatus;
    newStatus: ModelStatus;
    reason: string;
}

// ─── Alias Events (unified router/alias) ──────────────────────────────

/** Published when an alias is created */
export interface AliasCreatedEvent extends DomainEvent {
    detailType: 'AliasCreated';
    aliasId: string;
    displayName: string;
    capability: Capability;
    routeCount: number;
}

/** Published when an alias is updated */
export interface AliasUpdatedEvent extends DomainEvent {
    detailType: 'AliasUpdated';
    aliasId: string;
    changes: Record<string, unknown>;
}

/** Published when an alias is deleted */
export interface AliasDeletedEvent extends DomainEvent {
    detailType: 'AliasDeleted';
    aliasId: string;
}

// ─── Provider Events ──────────────────────────────────────────────────

/** Published when a provider is registered */
export interface ProviderCreatedEvent extends DomainEvent {
    detailType: 'ProviderCreated';
    providerId: string;
    displayName: string;
    type: ProviderType;
}

/** Published when a provider is updated */
export interface ProviderUpdatedEvent extends DomainEvent {
    detailType: 'ProviderUpdated';
    providerId: string;
    changes: Record<string, unknown>;
}

/** Published when a provider is deleted */
export interface ProviderDeletedEvent extends DomainEvent {
    detailType: 'ProviderDeleted';
    providerId: string;
}

// ─── Catalog Sync Events ──────────────────────────────────────────────

/** Published per provider after nightly catalog sync completes */
export interface CatalogSyncedEvent extends DomainEvent {
    detailType: 'CatalogSynced';
    providerId: string;
    modelsDiscovered: number;
    added: number;
    updated: number;
    deprecated: number;
    removed: number;
}

// ─── Policy Events ────────────────────────────────────────────────────

/** Published when a model policy is created */
export interface PolicyCreatedEvent extends DomainEvent {
    detailType: 'PolicyCreated';
    mode: PolicyMode;
}

/** Published when a model policy is updated */
export interface PolicyUpdatedEvent extends DomainEvent {
    detailType: 'PolicyUpdated';
    mode: PolicyMode;
    changes: Record<string, unknown>;
}

// ─── Async Job Completion Events ──────────────────────────────────────

/**
 * Published when an asynchronous model job reaches a terminal state.
 *
 * Distinct from `ModelInvoked` on purpose. `ModelInvoked` is a *billing* fact
 * consumed by the cost aggregator; this is a *control* fact consumed by the
 * pipelines async-job completion router, which resumes a Step Functions
 * execution that has been paused on a task token. Overloading `ModelInvoked` for
 * both would make every cost record look like a resumable job and would resume
 * executions on synchronous invocations that were never paused.
 *
 * `detail` keys are snake_case because the router's correlation paths read
 * `detail.job_id`, `detail.status` and `detail.tenant_id` — the platform-wide
 * event-detail convention.
 */
export interface ModelJobCompletedEvent extends DomainEvent {
    detailType: 'ModelJobCompleted';
    /** snake_case: read by the pipelines async-job router as `detail.job_id`. */
    job_id: string;
    /** snake_case: read as `detail.tenant_id`. */
    tenant_id: string;
    /** `completed` | `failed` — read as `detail.status`. */
    status: 'completed' | 'failed';
    invocationType: InvocationType;
    logicalModelId: string;
    provider: string;
    providerModelId: string;
    /** Where a caller fetches the full result. */
    statusUrl: string;
    /** Present when `status` is `failed`. */
    error?: { code: string; message: string };
}

// ─── Union Type ───────────────────────────────────────────────────────

/** Discriminated union of all domain events */
export type ModelServiceEvent =
    | ModelInvokedEvent
    | ModelInvocationFailedEvent
    | ModelStatusChangedEvent
    | ModelJobCompletedEvent
    | AliasCreatedEvent
    | AliasUpdatedEvent
    | AliasDeletedEvent
    | ProviderCreatedEvent
    | ProviderUpdatedEvent
    | ProviderDeletedEvent
    | CatalogSyncedEvent
    | PolicyCreatedEvent
    | PolicyUpdatedEvent;

/** All possible detailType values */
export type ModelServiceEventType = ModelServiceEvent['detailType'];
